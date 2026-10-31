"""Launch identities must come from discovery, never curated aliases or spelling guesses."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from test_apps import app_module, catalog_for, exe_app
from test_goal_candidates import BindingBackend, app

from flowpilot.backend import WindowsBackend
from flowpilot.commands import prepare_command, resolve_command
from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.models import AutomationError, Observation, Plan
from flowpilot.native import window_matches_app
from flowpilot.task_state import TaskProgress


def test_open_zcode_cannot_resolve_to_opencode(tmp_path):
    catalog = catalog_for(exe_app(tmp_path, "OpenCode", "OpenCode.exe"))
    goal = prepare_command("Open Zcode")
    assert resolve_command(goal, catalog) is goal
    assert catalog.search("Open Zcode") == []


def test_exact_zcode_launch_uses_its_discovered_identity_without_a_model(tmp_path):
    zcode = exe_app(tmp_path, "ZCode", "ZCode.exe")
    opencode = exe_app(tmp_path, "OpenCode", "OpenCode.exe")
    catalog = catalog_for(zcode, opencode)
    plan = resolve_command(prepare_command("Open Zcode"), catalog)
    assert isinstance(plan, Plan)
    assert plan.steps[0].args["app"] == "ZCode"


def test_command_words_are_not_stripped_from_a_real_installed_app_name(tmp_path):
    exact = exe_app(tmp_path, "Open Zcode", "Own.exe")
    other = exe_app(tmp_path, "ZCode", "ZCode.exe")
    catalog = catalog_for(exact, other)
    plan = resolve_command(prepare_command("Open Zcode"), catalog)
    assert isinstance(plan, Plan)
    assert plan.steps[0].args["app"] == "Open Zcode"


def test_absent_named_app_does_not_offer_other_apps_as_launch_substitutes():
    goal = GoalContext.from_text("Open Zcode and show Usage Stats")
    source = GoalCandidates(BindingBackend(app("OpenCode"), app("Different App")))
    source.progress = TaskProgress.from_goal(goal)
    assert not any(a.kind == "open_app" for a in source.generate(goal, Observation()))


def test_curated_aliases_and_package_process_names_are_not_injected(tmp_path):
    code = exe_app(tmp_path, "Microsoft Visual Studio Code", "Code.exe")
    calculator = app_module().InstalledApp("calc", "Calculator", "appsfolder",
                                          "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")
    catalog = catalog_for(code, calculator)
    assert catalog.search("vscode") == []
    assert catalog.search("VS Code") == []
    assert catalog.exact("calc") == []
    assert catalog.search("Calculator")[0].process_names == ()


def test_no_hardcoded_windows_apps_are_fabricated_when_discovery_is_empty(monkeypatch):
    module = app_module()

    @contextmanager
    def fake_com():
        yield type("Client", (), {"Dispatch": lambda self, name: object()})()

    monkeypatch.setattr(module, "_com_session", fake_com)
    monkeypatch.setattr(module, "_discover_apps_folder", lambda *a, **k: [])
    monkeypatch.setattr(module, "_discover_shortcuts", lambda *a, **k: [])
    monkeypatch.setattr(module, "_start_menu_roots", lambda *a: [])
    monkeypatch.setattr(module, "_discover_app_paths", lambda: [])
    monkeypatch.setattr(module, "_existing_path", lambda *a: "C:/Windows/exists.exe")
    assert module.discover_installed_apps() == []


def test_project_flag_does_not_inject_a_vscode_command_sequence(tmp_path, monkeypatch):
    module = app_module()
    catalog = catalog_for(exe_app(tmp_path, "Visual Studio Code", "Code.exe"))
    selected = catalog.search("Visual Studio Code")[0]
    dispatched = []
    monkeypatch.setattr(module.subprocess, "Popen", lambda *a, **k: dispatched.append(a))
    with pytest.raises(AutomationError, match="project|Project"):
        catalog.launch(selected, project=tmp_path)
    assert dispatched == []


def test_shared_executable_does_not_create_a_curated_or_process_only_alias(tmp_path):
    module = app_module()
    exe = exe_app(tmp_path, "Actual Host", "shared-host.exe")
    a = module.InstalledApp("a", "First App", "appsfolder", "first.id", executable=exe.target)
    b = module.InstalledApp("b", "Second App", "appsfolder", "second.id", executable=exe.target)
    entries = catalog_for(a, b).snapshot()
    assert len(entries) == 2
    assert all(not entry.process_names for entry in entries)
    assert all(not entry.aliases for entry in entries)


def test_unknown_explicit_app_does_not_read_an_unrelated_desktop_tree():
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.apps = catalog_for(app("OpenCode"))
    backend.native = SimpleNamespace(target=1)
    backend.observe = lambda **kwargs: pytest.fail("Unknown app must not fall back to unrelated UIA content")
    goal = GoalContext.from_text("Open Zcode and go to Usage Stats")
    backend.goal_progress = TaskProgress.from_goal(goal)
    state = backend.observe_goal(goal)
    assert state.foreground == 0 and state.controls == []


def test_exact_resolution_pins_a_unique_alias_to_its_registered_id(tmp_path):
    one = exe_app(tmp_path, "Editor", "One.exe", aliases=("Study Editor",))
    two = exe_app(tmp_path, "Editor", "Two.exe")
    plan = resolve_command(prepare_command("Open Study Editor"), catalog_for(one, two))
    assert isinstance(plan, Plan)
    assert plan.steps[0].args["_catalog_id"] == one.id


def test_later_unknown_app_cannot_reuse_an_earlier_app_scope():
    goal = GoalContext.from_text("Open OpenCode and then open Zcode")
    source = GoalCandidates(BindingBackend(app("OpenCode")))
    source.progress = TaskProgress.from_goal(goal)
    source.progress.requirements[0].verified = True
    assert not any(a.kind == "open_app" for a in source.generate(goal, Observation()))


def test_later_unknown_app_cannot_read_an_earlier_apps_tree():
    backend = WindowsBackend.__new__(WindowsBackend)
    backend.apps = catalog_for(app("OpenCode"))
    backend.native = SimpleNamespace(target=1,
        windows=lambda: [{"hwnd": 1, "title": "OpenCode", "app_id": "OpenCode"}],
        gui=SimpleNamespace(GetForegroundWindow=lambda: 1))
    backend.observe = lambda **kwargs: pytest.fail("Earlier app must not become the unknown app's observation")
    goal = GoalContext.from_text("Open OpenCode and then open Zcode")
    backend.goal_progress = TaskProgress.from_goal(goal)
    backend.goal_progress.requirements[0].verified = True
    assert backend.observe_goal(goal).foreground == 0


def test_one_discovered_registered_host_still_needs_positive_window_identity(tmp_path):
    module = app_module()
    host = exe_app(tmp_path, "Host", "shared-host.exe")
    registered = module.InstalledApp("registered", "Discovered Board", "appsfolder",
                                     "vendor.board", executable=host.target)
    selected = catalog_for(registered).exact("Discovered Board")[0]
    assert not window_matches_app(selected, {"process": "shared-host.exe", "app_id": ""})
    assert window_matches_app(selected, {"process": "shared-host.exe", "app_id": "vendor.board"})


def test_registered_app_without_window_app_id_matches_its_discovered_full_executable(tmp_path):
    executable = tmp_path / "unfamiliar.exe"
    executable.write_bytes(b"fixture")
    selected = app_module().InstalledApp(
        "appsfolder:vendor.board", "Board", "appsfolder", "vendor.board",
        executable=str(executable), process_names=("unfamiliar.exe",))
    assert window_matches_app(selected, {
        "process": "unfamiliar.exe", "app_id": "", "executable": str(executable)})


def test_registered_app_rejects_same_basename_from_another_installation(tmp_path):
    selected = app_module().InstalledApp(
        "appsfolder:vendor.board", "Board", "appsfolder", "vendor.board",
        executable=str(tmp_path / "owned" / "host.exe"), process_names=("host.exe",))
    assert not window_matches_app(selected, {
        "process": "host.exe", "app_id": "", "executable": str(tmp_path / "other" / "host.exe")})


def test_registered_app_rejects_conflicting_registration_even_when_executable_matches(tmp_path):
    selected = app_module().InstalledApp(
        "appsfolder:vendor.board", "Board", "appsfolder", "vendor.board",
        executable=str(tmp_path / "host.exe"), process_names=("host.exe",))
    assert not window_matches_app(selected, {
        "process": "host.exe", "app_id": "vendor.other", "executable": selected.executable})


def test_shared_discovered_executable_is_not_a_window_identity_fallback(tmp_path):
    shared = tmp_path / "host.exe"
    shared.write_bytes(b"fixture")
    records = [app_module().InstalledApp(
        f"appsfolder:{name}", name, "appsfolder", name, executable=str(shared))
        for name in ("vendor.board", "vendor.other")]
    for selected in catalog_for(*records).snapshot():
        assert not window_matches_app(selected, {
            "process": "host.exe", "app_id": "", "executable": str(shared)})
