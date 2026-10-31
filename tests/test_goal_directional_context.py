import json
import threading

import pytest
from test_jev_goals import goal_selector

from flowpilot.goals import GoalContext
from flowpilot.jev import SelectionError
from flowpilot.models import Action, Observation
from flowpilot.planning import PlanningFrame
from flowpilot.task_state import TaskProgress


def progress(goal):
    return TaskProgress.from_goal(GoalContext.from_text(goal))


def navigation():
    controls = [
        {"name": "Transforms", "type": "Button", "runtime_id": [1], "current_page": True},
        {"name": "Insights", "type": "Button", "runtime_id": [2]},
        {"name": "Open navigation", "type": "Button", "runtime_id": [3]},
    ]
    state = Observation(42, "Owned app", controls=controls)
    actions = [Action(str(i), "invoke", {"control": dict(c)}, "Invoke " + c["name"], 42)
               for i, c in enumerate(controls)]
    return state, actions


@pytest.mark.parametrize("goal", [
    "Navigate from Transforms to Insights",
    "Go from Transforms to Insights",
    "In Workbench navigate from Transforms to Insights",
    "Navigate from Transforms to the Insights feature page using the sidebar. Only view the page.",
])
def test_directional_navigation_preserves_destination_separately_from_source_and_constraints(goal):
    state = progress(goal)
    item = state.requirements[0]
    assert item.kind == "visit" and item.expected == "Insights"
    assert item.binding["source_context"] == "Transforms"
    assert state.goal == goal and item.text == goal
    state.observe(Observation(42, "Owned", landmarks=[{"name": "Transforms", "role": "heading"}]))
    assert state.completion_status() == "unverified"
    state.observe(Observation(42, "Owned", landmarks=[{"name": "Insights", "role": "heading"}]))
    assert state.completion_status() == "complete"


@pytest.mark.parametrize("goal", [
    "Navigate from Road to nowhere to Insights",
    "Navigate from Transforms to Insights. Send a message.",
    "Navigate from Transforms to Insights using a guessed shortcut",
    "Navigate from Transforms to",
])
def test_ambiguous_directional_forms_remain_unresolved(goal):
    state = progress(goal)
    assert state.requirements[0].kind == "unresolved"


def test_directional_quoted_labels_keep_payload_refs_in_bounded_public_progress():
    state = progress('Navigate from "private to source" to "private destination"')
    item = state.requirements[0]
    assert item.expected == "private destination" and item.binding["source_context"] == "private to source"
    public = state.public_state()
    immediate = public["immediate_requirement"]
    assert immediate == {"id": "r0", "kind": "visit", "desired_target": "[quoted text 2]",
                         "source_context": "[quoted text 1]"}
    assert "private" not in json.dumps(public)


def test_immediate_requirement_survives_full_progress_budget_without_dropping_requirements():
    state = progress(" then ".join("Go to " + str(i) + " " + "x" * 160 for i in range(20)))
    public = state.public_state()
    assert len(public["requirements"]) == 20 and len(public["remaining"]) == 20
    assert public["immediate_requirement"]["id"] == "r0"
    assert public["immediate_requirement"]["target_truncated"] is True
    assert len(json.dumps(public).encode("utf-8")) <= 2400


def test_unicode_current_destination_fits_budget_without_hiding_any_requirement_status():
    goal = " then ".join("Navigate from " + str(i) + " " + "x" * 60 + " to " + str(i) + " " + "\U0001f600" * 60
                         for i in range(20))
    public = progress(goal).public_state()
    assert len(public["requirements"]) == 20 and len(public["remaining"]) == 20
    assert public["immediate_requirement"]["target_truncated"] is True
    assert len(json.dumps(public).encode("utf-8")) <= 2400


def test_current_page_marker_proves_destination_but_visible_sidebar_label_does_not():
    state = progress("Go to Insights")
    observation, _ = navigation()
    state.observe(observation)
    assert state.completion_status() == "unverified"
    observation.controls[0]["current_page"] = False
    observation.controls[1]["current_page"] = True
    state.observe(observation)
    assert state.completion_status() == "complete"


@pytest.mark.parametrize("goal,expected", [
    ("Open Workbench and go to Sessions", "Workbench"),
    ('Open "Private Workbench" and go to Sessions', "[quoted text 1]"),
])
def test_first_launch_requirement_has_a_bounded_redacted_app_target(goal, expected):
    state = progress(goal).public_state()
    assert state["immediate_requirement"] == {"id": "r0", "kind": "open_app", "desired_target": expected}
    assert state["remaining"] == ["r0", "r1"]
    assert "Private Workbench" not in json.dumps(state)


def test_private_field_digest_is_not_published_as_an_action_target():
    state = progress('Type "private field contents"').public_state()
    assert "desired_target" not in state["immediate_requirement"]
    assert "private field contents" not in json.dumps(state)


@pytest.mark.parametrize("control_type", ["Edit", "Document", "Text", "", None])
def test_current_page_marker_on_a_non_navigation_control_cannot_prove_a_visit(control_type):
    state = progress("Go to Insights")
    state.observe(Observation(42, "Owned", controls=[{
        "name": "Insights", "type": control_type, "current_page": True,
    }]))
    assert state.completion_status() == "unverified"


def test_planning_frame_keeps_structured_progress_and_filters_unrelated_values():
    observation, _ = navigation()
    state = progress("Navigate from Transforms to Insights")
    observation.task_progress = state.public_state()
    observation.controls[0].update(value="private field value", body="private body")
    outgoing = PlanningFrame(observation, (), []).public(GoalContext.from_text(state.goal))
    assert outgoing["task_progress"] == observation.task_progress
    assert outgoing["controls"][0]["current_page"] is True
    assert "private" not in json.dumps(outgoing)


def test_assisted_selection_synthesizes_immediate_destination_without_changing_whole_goal():
    observation, actions = navigation()
    requests = []
    goal = "Navigate from Transforms to the Insights feature page using the sidebar. Only view the page."
    chosen = goal_selector("1", capture=requests).select_goal(goal, observation, actions, [], threading.Event())
    assert chosen is actions[1]
    state = requests[0]["state"]
    assert state["goal"] == goal
    assert state["task_progress"]["immediate_requirement"]["desired_target"] == "Insights"
    assert next(c for c in state["desktop"]["controls"] if c["name"] == "Transforms")["current_page"] is True
    assert "desired_target" in requests[0]["questions"]["action"]["instructions"]
    assert observation.task_progress == {}


def test_assisted_quoted_destination_is_redacted_even_when_caller_omits_progress():
    observation, actions = navigation()
    observation.controls[1]["name"] = actions[1].args["control"]["name"] = "private destination"
    requests = []
    goal_selector("1", capture=requests).select_goal(
        'Navigate from Transforms to "private destination"', observation, actions, [], threading.Event())
    assert "private destination" not in json.dumps(requests)
    assert requests[0]["state"]["task_progress"]["immediate_requirement"]["desired_target"] == "[quoted text 1]"


def test_wrong_source_selection_is_rejected_despite_high_confidence_without_substitution():
    observation, actions = navigation()
    requests = []
    with pytest.raises(SelectionError) as error:
        goal_selector("0", confidence=0.99, capture=requests).select_goal(
            "Navigate from Transforms to Insights", observation, actions, [], threading.Event())
    assert error.value.reason == "step_mismatch"
    assert error.value.context == {"requirement_id": "r0", "selected_id": "0", "destination_id": "1"}
    assert len(requests) == 1


@pytest.mark.parametrize("case", ["missing", "duplicate", "stale", "unrelated_prerequisite", "no_explicit_source"])
def test_source_guard_requires_an_explicit_source_and_one_fresh_destination_binding(case):
    observation, actions = navigation()
    goal, selected = "Navigate from Transforms to Insights", "0"
    if case == "missing":
        actions.pop(1)
    elif case == "duplicate":
        control = {"name": "Insights", "type": "Button", "runtime_id": [4]}
        observation.controls.append(control)
        actions.append(Action("duplicate", "invoke", {"control": control}, "Other Insights", 42))
    elif case == "stale":
        actions[1].args["control"]["runtime_id"] = [999]
    elif case == "unrelated_prerequisite":
        selected = "2"
    else:
        goal = "Go to Insights"
    chosen = goal_selector(selected).select_goal(goal, observation, actions, [], threading.Event())
    assert chosen.id == selected
