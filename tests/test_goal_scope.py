from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_goal_candidates import app

from flowpilot.apps import AppCatalog
from flowpilot.backend import WindowsBackend
from flowpilot.goals import GoalContext
from flowpilot.models import Observation
from flowpilot.native import NativeDesktop
from flowpilot.task_state import Requirement


def test_named_app_goal_does_not_read_an_unrelated_foreground_tree():
    backend = object.__new__(WindowsBackend)
    cline = replace(app("Cline", "cline"), process_names=("cline-app.exe",))
    backend.apps = AppCatalog(discover=lambda: [cline])
    windows = [{"hwnd": 10, "title": "Unrelated private work", "process": "editor.exe"}]
    backend.native = SimpleNamespace(target=10, windows=lambda: windows,
                                    gui=SimpleNamespace(GetForegroundWindow=lambda: 10))
    backend.observe = lambda **kwargs: pytest.fail("Unrelated UIA tree must not be read")
    state = backend.observe_goal(GoalContext.from_text("Open Cline and go to Schedules"))
    assert state.foreground == 0 and state.controls == [] and state.windows == []


def test_named_current_app_keeps_dynamic_control_perception():
    backend = object.__new__(WindowsBackend)
    cline = replace(app("Cline", "cline"), process_names=("cline-app.exe",))
    backend.apps = AppCatalog(discover=lambda: [cline])
    backend.native = SimpleNamespace(target=10, windows=lambda: [{
        "hwnd": 10, "title": "Cline", "process": "cline-app.exe", "app_id": "cline"}],
                                    gui=SimpleNamespace(GetForegroundWindow=lambda: 10))
    backend.observe = lambda **kwargs: Observation(10, "Cline", controls=[{"name": "Schedules"}])
    assert backend.observe_goal(GoalContext.from_text("In Cline go to Schedules")).controls == [{"name": "Schedules"}]


def test_named_app_keeps_other_apps_out_of_followup_selection():
    backend = object.__new__(WindowsBackend)
    entry = replace(app("Unfamiliar", "unknown"), process_names=("unknown.exe",))
    backend.apps = AppCatalog(discover=lambda: [entry])
    windows = [{"hwnd": 10, "title": "Unfamiliar", "process": "unknown.exe", "app_id": "unknown"},
               {"hwnd": 11, "title": "Unrelated work", "process": "other.exe"}]
    backend.native = SimpleNamespace(target=10, windows=lambda: windows,
                                    gui=SimpleNamespace(GetForegroundWindow=lambda: 10))
    backend.observe = lambda **kwargs: Observation(10, "Unfamiliar", windows=windows,
                                                   controls=[{"name": "Sessions"}])
    state = backend.observe_goal(GoalContext.from_text("In Unfamiliar go to Sessions"))
    assert [window["hwnd"] for window in state.windows] == [10]
    assert state.controls == [{"name": "Sessions"}]


def test_open_app_reader_requires_one_current_catalog_identity_and_matching_window():
    backend = object.__new__(WindowsBackend)
    entry = replace(app("Workbench", "unknown"), process_names=("unknown.exe",))
    backend.apps = AppCatalog(discover=lambda: [entry])
    backend.apps.validate = lambda app: app
    windows = [{"hwnd": 10, "title": "Project", "process": "unknown.exe", "app_id": "unknown"}]
    backend.native = SimpleNamespace(windows=lambda: windows)
    requirement = Requirement("r0", "Open Workbench", 0, 14, kind="open_app", expected="Workbench")
    assert backend.read_requirement(requirement)
    windows[0]["app_id"] = "unrelated"
    assert not backend.read_requirement(requirement)


def test_cloaked_window_does_not_prove_the_app_is_already_open_for_interaction():
    backend = object.__new__(WindowsBackend)
    entry = replace(app("Workbench", "unknown"), process_names=("unknown.exe",))
    backend.apps = AppCatalog(discover=lambda: [entry])
    backend.apps.validate = lambda app: app
    window = {"hwnd": 10, "title": "Workbench", "process": "unknown.exe", "app_id": "unknown", "cloaked": True}
    backend.native = SimpleNamespace(windows=lambda: [window])
    requirement = Requirement("r0", "Open Workbench", 0, 14, kind="open_app", expected="Workbench")
    assert not backend.read_requirement(requirement)
    window["cloaked"] = False
    assert backend.read_requirement(requirement)


def test_button_and_item_affordances_do_not_duplicate_invocation_choices():
    button = SimpleNamespace(element_info=SimpleNamespace(control_type="Button"), iface_invoke=object())
    item = SimpleNamespace(element_info=SimpleNamespace(control_type="ListItem"), iface_invoke=object())
    assert NativeDesktop.pattern_operations(button) == ["invoke"]
    assert NativeDesktop.pattern_operations(item) == ["activate"]


def test_readonly_and_leaf_patterns_are_state_evidence_without_fake_actuators():
    control = SimpleNamespace(element_info=SimpleNamespace(control_type="Custom"),
        iface_value=SimpleNamespace(CurrentIsReadOnly=True),
        iface_expand_collapse=SimpleNamespace(CurrentExpandCollapseState=3),
        iface_scroll=SimpleNamespace(CurrentVerticallyScrollable=False))
    assert NativeDesktop.pattern_operations(control) == []
