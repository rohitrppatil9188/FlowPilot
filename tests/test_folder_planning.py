"""Directory navigation must use a directory capability, never a field write."""

import json
import threading
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest

from flowpilot.backend import WindowsBackend
from flowpilot.goals import GoalContext
from flowpilot.models import Action, AutomationError, Observation, Result
from flowpilot.native_planner import FlowPilotToolSession
from flowpilot.navigation import FolderNavigation, resolve_folder
from flowpilot.planner_runtime import PlannerRuntime
from flowpilot.planning import PlanningFrame


def folder_state(path, *, requirement="open_path"):
    return Observation(21, "Owned folder", [{"hwnd": 21, "pid": 101, "title": "Owned folder",
        "class_name": "CabinetWClass", "shell_folder": True, "folder_path": str(path)}],
        [{"name": "Search", "type": "Edit", "runtime_id": [4], "enabled": True,
          "patterns": ["set_value"], "value": "private search contents"}],
        uia_generation="owned", task_progress={"immediate_requirement": {"id": "r0", "kind": requirement}})


def propose(kind, target="current", **args):
    return {"status": "action", "remaining": ["Reach the destination"],
            "operation": {"kind": kind, "target": target, "args": args}}


def test_current_shell_folder_has_a_local_reference_without_exporting_its_path(tmp_path):
    state = folder_state(tmp_path)
    public = PlanningFrame(state, (), []).public(GoalContext.from_text("Open the requested child folder"))
    assert public["folder_navigation"] == {"folder_ref": "w0", "name": tmp_path.name, "tool": "open_path"}
    assert str(tmp_path) not in json.dumps(public)
    assert "private search contents" not in json.dumps(public)
    state.windows[0]["hwnd"] = 99  # An unrelated folder window cannot supply the current directory.
    assert "folder_navigation" not in PlanningFrame(state, (), []).public(GoalContext.from_text("Navigate"))


def test_child_navigation_resolves_the_observed_folder_reference_locally(tmp_path):
    child = tmp_path / "a different child 27"
    child.mkdir()
    frame = PlanningFrame(folder_state(tmp_path), (), [])
    choice = frame.resolve(propose("open_path", folder_ref="w0", relative_path=child.name),
                           GoalContext.from_text("Open the requested child folder"))
    assert choice.intent.kind == "open_path"
    assert dict(choice.intent.args) == {"path": str(child.resolve())}


def test_absolute_navigation_accepts_the_current_observed_folder_window(tmp_path):
    destination = tmp_path / "other destination"
    destination.mkdir()
    frame = PlanningFrame(folder_state(tmp_path), (), [])
    choice = frame.resolve(propose("open_path", "w0", path=str(destination)),
                           GoalContext.from_text("Go to the requested drive"))
    assert choice.intent.kind == "open_path"
    assert dict(choice.intent.args) == {"path": str(destination)}
    assert choice.observation.foreground == 21


@pytest.mark.parametrize("mode", ["other_app", "other_window", "unknown_ref"])
def test_path_window_target_cannot_rebind_an_unrelated_or_unknown_window(tmp_path, mode):
    state = folder_state(tmp_path)
    target = "w0"
    if mode == "other_app":
        state.windows[0].pop("shell_folder")
    elif mode == "other_window":
        state.windows.append({**state.windows[0], "hwnd": 22})
        target = "w1"
    else:
        target = "w99"
    with pytest.raises(AutomationError):
        PlanningFrame(state, (), []).resolve(propose("open_path", target, path=str(tmp_path)),
                                             GoalContext.from_text("Go to a requested drive"))


@pytest.mark.parametrize("args", [
    {"folder_ref": "w99", "relative_path": "child"},
    {"folder_ref": "w0", "relative_path": "../outside"},
    {"folder_ref": "w0", "relative_path": "C:\\outside"},
    {"folder_ref": "w0", "relative_path": "child", "path": "D:\\"},
    {"relative_path": "child"},
])
def test_folder_reference_rejects_ambiguous_or_escaping_paths(tmp_path, args):
    with pytest.raises(AutomationError):
        PlanningFrame(folder_state(tmp_path), (), []).resolve(propose("open_path", **args),
                                                             GoalContext.from_text("Navigate"))


@pytest.mark.parametrize("requirement", ["open_path", "visit"])
@pytest.mark.parametrize("kind,target,args", [
    ("set_value", "c0", {"text": "D drive"}),
    ("type_text", "c0", {"text": "D drive"}),
    ("type_text", "current", {"text": "D drive"}),
    ("keys", "current", {"keys": ["enter"]}),
])
def test_directory_destination_rejects_field_input_before_binding(tmp_path, requirement, kind, target, args):
    frame = PlanningFrame(folder_state(tmp_path, requirement=requirement), (), [])
    with pytest.raises(AutomationError, match="open_path"):
        frame.resolve(propose(kind, target, **args), GoalContext.from_text("Go to the requested drive"))


def test_explicit_search_and_other_app_fields_remain_available(tmp_path):
    context = GoalContext.from_text('Type "query" into Search and then go to the requested folder')
    state = folder_state(tmp_path, requirement="field_value")
    assert PlanningFrame(state, (), []).resolve(propose("set_value", "c0", text_ref=1), context).intent.kind == "set_value"
    state = folder_state(tmp_path, requirement="visit")
    state.windows[0].pop("shell_folder")
    assert PlanningFrame(state, (), []).resolve(propose("set_value", "c0", text="Settings"), context).intent.kind == "set_value"


def test_directory_outcome_cannot_be_claimed_by_typing_even_before_interpretation(tmp_path):
    frame = PlanningFrame(folder_state(tmp_path, requirement="unresolved"), (), [])
    with pytest.raises(AutomationError, match="open_path"):
        frame.resolve(propose("set_value", "c0", text="a drive"), GoalContext.from_text("Navigate"),
                      outcome_kind="open_path")


def owned_folder_session(tmp_path):
    """Real native tool/controller/navigation/readback code; only the Shell boundary is owned."""
    from test_planner_bridge import Selector

    first, destination = tmp_path / "prior drive", tmp_path / "requested drive"
    child = destination / "test folder 63"
    first.mkdir()
    child.mkdir(parents=True)
    location, dispatches = [first], []
    window = SimpleNamespace(HWND=21,
        Document=SimpleNamespace(Folder=SimpleNamespace(Self=SimpleNamespace(Path=str(first)))))

    def navigate(path):
        dispatches.append(path)
        location[0] = Path(path)
        window.Document.Folder.Self.Path = path

    window.Navigate2 = navigate
    native = SimpleNamespace(target=21, focus=lambda hwnd: None, window_ready=lambda hwnd: hwnd == 21,
        gui=SimpleNamespace(GetClassName=lambda hwnd: "CabinetWClass", GetForegroundWindow=lambda: 21))
    native.windows = lambda: folder_state(location[0]).windows
    navigator = FolderNavigation(native, shell_factory=lambda: SimpleNamespace(Windows=lambda: [window]))
    backend = SimpleNamespace(journal=None, native=native, executed=[],
        apps=SimpleNamespace(snapshot=lambda: (), exact=lambda app: ()), validate=lambda action: None)

    def candidates(intent, observation):
        args = dict(intent.args)
        if intent.kind == "open_path":
            args["path"] = str(resolve_folder(args["path"]))
        return [Action("owned", intent.kind, args, "Owned operation")]

    def execute(action, cancel):
        backend.executed.append(action)
        if action.kind == "open_path":
            return navigator.open(action.args["path"], cancel)
        return Result(True, "Field write accepted", operation=action.kind)

    backend.candidates, backend.execute = candidates, execute
    backend.read_requirement = lambda requirement: WindowsBackend.read_requirement(backend, requirement)
    runtime = PlannerRuntime(backend, Selector(), require_approval=False,
        observe=lambda app, query: deepcopy(folder_state(location[0], requirement="unresolved")))
    control = FlowPilotToolSession(runtime, "Go to the requested drive and open the child folder", threading.Event())
    control.start()
    frame = control.call("flowpilot_interpret", {"requirements": [
        {"id": "r0", "kind": "open_path", "expected": str(destination), "binding_json": "{}", "persistent": False},
        {"id": "r1", "kind": "open_path", "expected": str(child), "binding_json": "{}", "persistent": True}],
        "app": "Owned folder manager", "query": ""})["observation"]
    return control, runtime, backend, frame, destination, child, location, dispatches


def act(control, frame, kind, target="current", *, requirement=None, outcome=None, **args):
    return control.call("flowpilot_choose_and_execute", {"snapshot": frame["snapshot"], "step": "Reach destination",
        "operations": [{"kind": kind, "target": target, "args_json": json.dumps(args)}],
        "requirement": requirement, "outcome_json": json.dumps(outcome) if outcome else None})


def test_native_window_bound_navigation_verifies_drive_and_child_once_each(tmp_path):
    control, runtime, backend, frame, destination, child, location, dispatches = owned_folder_session(tmp_path)
    try:
        drive = act(control, frame, "open_path", "w0", path=str(destination), requirement="r0",
                    outcome={"kind": "open_path", "expected": str(destination)})
        assert drive["status"] == "executed" and drive["requirement_verified"]
        child_result = act(control, drive["observation"], "open_path", "w0", folder_ref="w0",
                           relative_path=child.name, requirement="r1",
                           outcome={"kind": "open_path", "expected": str(child)})
        assert child_result["status"] == "complete" and not child_result["progress"]["remaining"]
        assert location[0] == child
        assert dispatches == [str(destination.resolve()), str(child.resolve())]
    finally:
        control.close()


def test_window_bound_navigation_still_refuses_a_changed_process_before_input(tmp_path):
    control, runtime, backend, frame, destination, _, _, dispatches = owned_folder_session(tmp_path)
    try:
        original_observe = runtime.observe_scope
        def replaced_window(app, query):
            observed = original_observe(app, query)
            observed.windows[0]["pid"] = 999
            return observed
        runtime.observe_scope = replaced_window
        result = act(control, frame, "open_path", "w0", path=str(destination), requirement="r0",
                     outcome={"kind": "open_path", "expected": str(destination)})
        assert result["status"] == "needs_replan"
        assert not dispatches and not backend.executed and not runtime.session.uncertain
    finally:
        control.close()


def test_stale_native_snapshot_returns_fresh_evidence_without_replaying_input(tmp_path):
    control, runtime, backend, old_frame, destination, _, _, dispatches = owned_folder_session(tmp_path)
    try:
        newest = control.call("flowpilot_observe", {"app": "Owned folder manager", "query": ""})
        assert newest["snapshot"] != old_frame["snapshot"]
        stale = act(control, old_frame, "open_path", "w0", path=str(destination), requirement="r0",
                    outcome={"kind": "open_path", "expected": str(destination)})
        assert stale["status"] == "needs_replan"
        assert not backend.executed and not dispatches and not runtime.session.uncertain
        refreshed = stale["observation"]
        assert refreshed["snapshot"] == runtime.session.frame_id
        assert refreshed["snapshot"] != old_frame["snapshot"]
        resumed = act(control, refreshed, "open_path", "w0", path=str(destination), requirement="r0",
                      outcome={"kind": "open_path", "expected": str(destination)})
        assert resumed["status"] == "executed" and resumed["requirement_verified"]
        assert dispatches == [str(destination.resolve())]
    finally:
        control.close()


def test_native_task_replans_wrong_search_write_and_verifies_both_folder_destinations(tmp_path):
    control, runtime, backend, frame, destination, child, _, dispatches = owned_folder_session(tmp_path)
    try:
        wrong = act(control, frame, "set_value", "c0", text="D drive")  # Null outcome must not bypass the guard.
        assert wrong["status"] == "needs_replan" and "open_path" in wrong["detail"]
        assert not backend.executed and not dispatches and not runtime.session.uncertain
        assert runtime.session.progress.remaining == ("r0", "r1")
        drive = act(control, wrong["observation"], "open_path", path=str(destination), requirement="r0",
                    outcome={"kind": "open_path", "expected": str(destination)})
        assert drive["status"] == "executed" and drive["requirement_verified"]
        assert runtime.session.progress.remaining == ("r1",)
        finished = act(control, drive["observation"], "open_path", folder_ref="w0", relative_path=child.name,
                       requirement="r1", outcome={"kind": "open_path", "expected": str(child)})
        assert finished["status"] == "complete" and not finished["progress"]["remaining"]
        assert [action.kind for action in backend.executed] == ["open_path", "open_path"]
        assert dispatches == [str(destination.resolve()), str(child.resolve())]
    finally:
        control.close()


def test_changed_current_folder_cannot_inherit_a_relative_navigation_reference(tmp_path):
    control, runtime, backend, frame, destination, child, location, dispatches = owned_folder_session(tmp_path)
    # Preserve HWND/PID/title/class while changing only its real directory.
    location[0] = destination
    try:
        reply = act(control, frame, "open_path", folder_ref="w0", relative_path=child.name)
        assert reply["status"] == "needs_replan" and reply["reason"] == "StaleBinding"
        assert not backend.executed and not dispatches and not runtime.session.uncertain
    finally:
        control.close()


def test_accepted_receipt_without_actual_folder_location_does_not_complete_the_task(tmp_path):
    control, runtime, backend, frame, destination, _, _, dispatches = owned_folder_session(tmp_path)
    try:
        backend.execute = lambda action, cancel: Result(True, "Accepted without moving")
        reply = act(control, frame, "open_path", path=str(destination), requirement="r0",
                    outcome={"kind": "open_path", "expected": str(destination)})
        assert reply["status"] == "executed" and not reply["requirement_verified"]
        assert runtime.session.progress.remaining == ("r0", "r1")
        assert not dispatches
        assert control.call("flowpilot_finish", {})["status"] != "complete"
    finally:
        control.close()
