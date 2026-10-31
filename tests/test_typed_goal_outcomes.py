"""Regression coverage for generic task semantics and independent effect readback."""

import json

import pytest

from flowpilot.goals import GoalContext
from flowpilot.models import Action, Observation, Result
from flowpilot.task_state import TaskProgress


def progress(goal):
    return TaskProgress.from_goal(GoalContext.from_text(goal))


@pytest.mark.parametrize("verb,kind", [
    ("select", "select"), ("choose", "select"), ("activate", "activate"),
    ("click", "invoke"), ("invoke", "invoke"), ("press", "invoke"),
])
def test_app_scope_exposes_generic_in_app_operation_without_becoming_unresolved(verb, kind):
    state = progress(f"In Workbench {verb} Advanced mode")
    item = state.requirements[0]
    assert (item.kind, item.expected) == (kind, "Advanced mode")
    assert item.binding["requested_app"] == "Workbench"
    assert item.text == state.goal[item.start:item.end]


@pytest.mark.parametrize("goal", [
    'Open folder "D:\\"', 'Open directory "D:\\"', 'Open path "D:\\"', 'Open "D:\\"',
])
def test_absolute_open_target_is_a_path_requirement_and_keeps_local_path_private(goal):
    state = progress(goal)
    assert (state.requirements[0].kind, state.requirements[0].expected) == ("open_path", "D:\\")
    public = state.public_state()
    assert "D:" not in json.dumps(public)
    assert "desired_target" not in public["immediate_requirement"]


def test_launch_before_explicit_same_app_close_is_a_milestone_and_does_not_reopen_it():
    state = progress("Open Workbench then close Workbench")
    open_state = Observation(42, "Workbench")
    state.observe(open_state, lambda item: item.kind == "open_app")
    assert state.remaining == ("r1",)
    state.record(Action("close", "close_window", {"target": "Workbench"}, "Close", 42),
                 Result(True, "Closed", operation="close_window", effect_verified=True))
    state.observe(Observation(), lambda item: item.kind == "close_window")
    assert state.completion_status() == "complete"


def test_launch_remains_persistent_when_a_different_app_is_closed():
    state = progress("Open Workbench then close Other app")
    state.observe(Observation(42, "Workbench"), lambda item: item.kind == "open_app")
    state.record(Action("close", "close_window", {"target": "Other app"}, "Close other", 99),
                 Result(True, "Closed", operation="close_window", effect_verified=True))
    state.observe(Observation(), lambda item: item.kind == "close_window")
    assert state.requirements[0].verified is False
    assert state.completion_status() != "complete"


def test_explicit_operation_acceptance_cannot_prove_a_window_effect():
    state = progress("Close Workbench")
    state.record(Action("close", "close_window", {"target": "Workbench", "_pid": 7}, "Close", 42),
                 Result(True, "Accepted", operation="close_window", effect_verified=False))
    assert state.completion_status() == "unverified"
    assert state.requirements[0].binding["hwnd"] == 42
    state.observe(Observation(), lambda item: item.binding.get("hwnd") == 42)
    assert state.completion_status() == "complete"


def test_typed_override_preserves_original_goal_order_status_and_constraints():
    goal = 'Go to Home then Inspect "private body". Only view the page'
    state = progress(goal)
    first = state.requirements[0]
    state.observe(Observation(42, "Workbench", landmarks=[{"name": "Home", "role": "heading"}]))
    override = getattr(state, "override_requirement", None)
    assert callable(override), "TaskProgress needs a typed requirement override"
    override("r1", kind="visit", expected="Settings", binding={"requested_app": "Workbench"})
    assert state.goal == goal
    assert first.verified and first.evidence_class == "code"
    assert [(item.id, state.goal[item.start:item.end]) for item in state.requirements] == [
        ("r0", "Go to Home"), ("r1", 'Inspect "private body". Only view the page'),
    ]
    assert (state.requirements[1].kind, state.requirements[1].expected) == ("visit", "Settings")
    state.observe(Observation(42, "Workbench", landmarks=[{"name": "Settings", "role": "heading"}]))
    assert state.completion_status() == "complete"
    assert "private body" not in json.dumps(state.public_state())
