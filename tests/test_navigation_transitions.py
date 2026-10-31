"""Accepted navigation gets fresh evidence without inheriting an old title."""

import threading
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from flowpilot.models import Action, AutomationError, Cancelled, Observation, Result, StaleBinding
from flowpilot.native_operations import execute_operation


def navigation_fixture(monkeypatch, kind="select"):
    import win32process

    state = {"title": "Owned home", "pid": 44, "class": "OwnedClass", "foreground": 21, "exists": True}
    calls = []
    pattern = SimpleNamespace(CurrentIsSelected=False)

    def dispatch():
        calls.append(kind)
        state["title"] = "Owned destination"
        pattern.CurrentIsSelected = True

    pattern.Select = pattern.Invoke = dispatch
    native = SimpleNamespace(gui=SimpleNamespace(
        GetForegroundWindow=lambda: state["foreground"], GetWindowText=lambda hwnd: state["title"],
        GetClassName=lambda hwnd: state["class"]),
        control=lambda args, hwnd: SimpleNamespace(iface_selection_item=pattern, iface_invoke=pattern))

    def safe(hwnd):
        if not state["exists"]:
            raise AutomationError("Owned window no longer exists")

    native.ensure_safe = safe
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, state["pid"]))
    request = {"hwnd": 21, "pid": 44, "title": "Owned home", "foreground": 21, "kind": kind,
               "control": {"name": "Destination", "type": "TreeItem", "runtime_id": [4]}, "args": {}}
    return native, state, pattern, calls, request


@pytest.mark.parametrize("kind", ["select", "invoke", "activate"])
def test_accepted_navigation_title_change_requires_fresh_effect_proof(monkeypatch, kind):
    native, state, _, calls, request = navigation_fixture(monkeypatch, kind)
    result = execute_operation(native, request, threading.Event(), time.monotonic_ns() + 1_000_000_000)
    assert calls == [kind] and state["title"] == "Owned destination"
    assert result.verified and result.evidence_class == "operation" and result.effect_verified is False
    assert result.evidence["requires_fresh_observation"] is True


@pytest.mark.parametrize("boundary", ["pid", "foreground", "class", "exists", "cancel"])
def test_navigation_title_change_does_not_hide_identity_loss_or_cancellation(monkeypatch, boundary):
    native, state, pattern, calls, request = navigation_fixture(monkeypatch)
    cancel = threading.Event()
    original = pattern.Select

    def dispatch():
        original()
        if boundary == "cancel":
            cancel.set()
        else:
            state[boundary] = {"pid": 55, "foreground": 33, "class": "Replacement", "exists": False}[boundary]

    pattern.Select = dispatch
    with pytest.raises((AutomationError, Cancelled, StaleBinding)):
        execute_operation(native, request, cancel, time.monotonic_ns() + 1_000_000_000)
    assert calls == ["select"]


def test_navigation_title_drift_before_dispatch_sends_no_input(monkeypatch):
    native, state, _, calls, request = navigation_fixture(monkeypatch)
    state["title"] = "Unexpected before input"
    with pytest.raises(StaleBinding, match="title"):
        execute_operation(native, request, threading.Event(), time.monotonic_ns() + 1_000_000_000)
    assert calls == []


def test_title_transition_without_stable_class_identity_remains_uncertain(monkeypatch):
    native, _, _, calls, request = navigation_fixture(monkeypatch)
    del native.gui.GetClassName
    with pytest.raises(StaleBinding, match="title"):
        execute_operation(native, request, threading.Event(), time.monotonic_ns() + 1_000_000_000)
    assert calls == ["select"]


def test_three_original_outcomes_continue_after_drive_title_transition(monkeypatch, tmp_path):
    from test_planner_bridge import Selector

    from flowpilot.backend import WindowsBackend
    from flowpilot.native_planner import FlowPilotToolSession
    from flowpilot.planner_runtime import PlannerRuntime

    native, identity, _, _, _ = navigation_fixture(monkeypatch)
    drive = tmp_path / "owned-drive"
    folder = drive / "Snapshots"
    folder.mkdir(parents=True)
    app = SimpleNamespace(id="owned.files", name="Owned files", kind="appsfolder")
    backend = SimpleNamespace(journal=None, executed=[], opened=False, state=Observation(), native=native,
        apps=SimpleNamespace(snapshot=lambda: (app,), exact=lambda name: (app,) if name == app.name else ()))
    backend.native.target = 21
    backend.native.windows = lambda: deepcopy(backend.state.windows)
    backend.native.window_ready = lambda hwnd: identity["exists"] and hwnd == 21
    backend.validate = lambda action: None

    def show(path, title, control_name, operation, rid):
        identity["title"] = title
        backend.state = Observation(21, title, [{"hwnd": 21, "pid": 44, "title": title,
            "class_name": "OwnedClass", "shell_folder": True, "folder_path": str(path)}],
            [{"name": control_name, "type": "TreeItem", "runtime_id": rid,
              "patterns": [operation], "enabled": True}] if control_name else [], uia_generation="owned")

    def candidates(intent, observed):
        return [Action("owned", intent.kind, {"control": observed.controls[0], "_pid": 44,
            "_title": observed.title}, "Owned navigation", 21)] if observed.controls else [
            Action("owned", "open_app", {"app": app.name, "_app_id": app.id}, "Open owned files")]

    def execute(action, cancel):
        backend.executed.append(action.kind)
        if action.kind == "open_app":
            backend.opened = True
            show(tmp_path, "Owned home", "Owned disk", "select", [4])
            return Result(True, "Owned app opened")
        before = backend.state.title
        pattern = SimpleNamespace(CurrentIsSelected=False)
        def dispatch():
            pattern.CurrentIsSelected = True
            if action.kind == "select":
                show(drive, "Owned disk", "Snapshots", "activate", [5])
            else:
                show(folder, "Snapshots", "", "", [])
        pattern.Select = pattern.Invoke = dispatch
        backend.native.control = lambda args, hwnd: SimpleNamespace(iface_selection_item=pattern, iface_invoke=pattern)
        return execute_operation(backend.native, {"hwnd": 21, "pid": 44, "title": before,
            "foreground": 21, "kind": action.kind, "control": action.args["control"], "args": {}},
            cancel, time.monotonic_ns() + 1_000_000_000)

    backend.candidates, backend.execute = candidates, execute
    backend.read_requirement = lambda requirement: (backend.opened if requirement.kind == "open_app"
        else WindowsBackend.read_requirement(backend, requirement))
    runtime = PlannerRuntime(backend, Selector(), require_approval=False,
                             observe=lambda app, query: deepcopy(backend.state))
    control = FlowPilotToolSession(runtime, "Open Owned files and go to Owned disk and open Snapshots folder",
                                   threading.Event())
    control.start()
    try:
        frame = control.call("flowpilot_interpret", {"requirements": [
            {"id": "r0", "kind": "open_app", "expected": app.name, "binding_json": "{}", "persistent": False},
            {"id": "r1", "kind": "open_path", "expected": str(drive), "binding_json": "{}", "persistent": False},
            {"id": "r2", "kind": "open_path", "expected": str(folder), "binding_json": "{}", "persistent": True}],
            "app": app.name, "query": ""})["observation"]
        for index, kind, target, expected in ((0, "open_app", "a0", app.name),
                (1, "select", "c0", str(drive)), (2, "activate", "c0", str(folder))):
            import json

            reply = control.call("flowpilot_choose_and_execute", {"snapshot": frame["snapshot"],
                "step": "Reach the next original destination", "operations": [
                    {"kind": kind, "target": target, "args_json": "{}"}], "requirement": f"r{index}",
                "outcome_json": json.dumps({"kind": "open_app" if index == 0 else "open_path", "expected": expected})})
            if index == 1:
                assert reply["status"] == "executed" and not reply["effect_verified"]
                assert runtime.session.progress.remaining == ("r2",)
            if index < 2:
                assert reply["status"] == "executed", reply
                frame = reply["observation"]
        assert reply["status"] == "complete" and not reply["progress"]["remaining"]
        assert backend.executed == ["open_app", "select", "activate"]
        assert backend.state.windows[0]["folder_path"] == str(folder)
    finally:
        control.close()
