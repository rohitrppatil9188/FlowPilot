"""Shared failures reproduced without app-specific execution recipes."""

import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_goal_candidates import BindingBackend, app
from test_goal_engine import Backend, Source, context
from test_jev_goals import goal_selector

from flowpilot.engine import GoalRunner
from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.jev import SelectionError
from flowpilot.models import Action, AutomationError, Observation
from flowpilot.task_state import TaskProgress


def test_save_output_path_is_not_a_directory_creation_argument():
    goal = GoalContext.from_text('Open Workbench and create a new file and type "hello" and save as "D:/Local/out.txt"')
    actions = GoalCandidates(BindingBackend(app("Workbench"))).generate(goal, Observation())
    assert not any(a.kind == "mkdir" and a.args.get("path") == "D:/Local/out.txt" for a in actions)


def test_explicit_directory_with_extension_remains_a_directory_argument():
    goal = GoalContext.from_text('Create a folder "D:/Local/versions.txt"')
    actions = GoalCandidates(BindingBackend()).generate(goal, Observation())
    assert any(a.kind == "mkdir" and a.args.get("path") == "D:/Local/versions.txt" for a in actions)


def test_later_app_name_is_not_offered_during_an_earlier_in_app_step():
    goal = GoalContext.from_text("Open Workbench and open the model picker and then open Settings")
    source = GoalCandidates(BindingBackend(app("Workbench"), app("Settings")))
    source.progress = TaskProgress.from_goal(goal)
    source.progress.requirements[0].verified = True
    state = Observation(10, "Workbench", controls=[{
        "name": "Models", "type": "Button", "runtime_id": [23], "rect": [1, 1, 30, 30]}])
    actions = source.generate(goal, state)
    assert not any(a.kind == "open_app" and a.args["app"] == "Settings" for a in actions)
    assert any(a.kind == "click" and a.args.get("name") == "Models" for a in actions)


def test_progress_identifies_next_requirement_with_redacted_source():
    progress = TaskProgress.from_goal(GoalContext.from_text('Open Workbench and type "private body"'))
    progress.requirements[0].verified = True
    state = progress.public_state()
    assert state["next_requirement"] == "r1"
    assert "private body" not in str(state)


def test_unscoped_uncertainty_refreshes_once_and_uses_new_progress_evidence():
    backend = Backend()
    reads, selected, events = [], [], []

    def observe():
        reads.append(True)
        return Observation(10, "Loaded" if len(reads) > 1 else "Loading")

    backend.observe = observe
    source = SimpleNamespace(filtered_controls=0, generate=lambda *args: [Source.action])

    def select(goal, state, candidates, history, cancel):
        selected.append(state)
        if len(selected) == 1:
            raise SelectionError("No match", reason="no_match")
        assert state.task_progress, "Recovery must refresh the requirement evidence too"
        return candidates[0] if not history else Action("done", "goal_done", {}, "Done")

    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(backend, SimpleNamespace(select_goal=select), emit=events.append,
                   source=source, require_approval=False).run(context(), threading.Event())
    assert [s.title for s in selected[:2]] == ["Loading", "Loaded"]
    assert len(backend.executed) == 1
    assert len([e for e in events if e["status"] == "recovery"]) == 1


def test_persistent_model_abstention_is_bounded_without_any_dispatch():
    calls = []

    def select(*args):
        calls.append(True)
        raise SelectionError("No match", reason="no_match")

    backend = Backend()
    with pytest.raises(SelectionError):
        GoalRunner(backend, SimpleNamespace(select_goal=select), source=Source(),
                   require_approval=False).run(context(), threading.Event())
    assert len(calls) == 2 and backend.executed == []


def test_one_exact_required_window_focus_is_a_prerequisite_without_model_guessing():
    goal = GoalContext.from_text("In Workbench open the Models panel")
    backend = BindingBackend(replace(app("Workbench"), process_names=("workbench.exe",)))
    source = GoalCandidates(backend)
    source.progress = TaskProgress.from_goal(goal)
    actions = source.generate(goal, Observation(windows=[{
        "hwnd": 10, "title": "Workbench", "process": "workbench.exe", "app_id": "Workbench"}]))
    assert source.required_action in actions
    assert source.required_action.kind == "focus_window"
    assert source.required_action.target_hwnd == 10


@pytest.mark.parametrize("choice,reason,phrase", [
    ("stop", "no_match", "abstained"),
    ("invented", "invalid_choice", "not in"),
])
def test_model_abstention_and_invalid_ids_have_distinct_diagnostics(choice, reason, phrase):
    selector = goal_selector(choice=choice)
    try:
        with pytest.raises(SelectionError) as caught:
            selector.select_goal("Choose", Observation(), [Source.action], [], threading.Event())
        assert caught.value.reason == reason
        assert phrase in str(caught.value)
    finally:
        selector.close()
