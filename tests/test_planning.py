import importlib
import importlib.util
import json
import threading

import httpx
import pytest
from test_goal_candidates import BindingBackend, app, observation

from flowpilot.goals import GoalContext
from flowpilot.models import AutomationError, Cancelled, Observation


def planning():
    assert importlib.util.find_spec("flowpilot.planning"), "General next-operation planner is missing"
    return importlib.import_module("flowpilot.planning")


def planner(response, captured=None, **kwargs):
    def handle(request):
        if captured is not None:
            captured.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response)}}]})
    return planning().TokenHarborPlanner("test-key", client=httpx.Client(transport=httpx.MockTransport(handle)), **kwargs)


def response(kind, target="current", args=None):
    return {"status": "action", "remaining": ["Finish the requested goal"],
            "operation": {"kind": kind, "target": target, "args": args or {}}}


def test_planner_binds_new_control_by_current_reference_without_a_label_command():
    backend = BindingBackend()
    state = observation()
    p = planner(response("click", "c0"))
    choice = p.plan(GoalContext.from_text("Show the unfamiliar workflow panel"), state, (), [], threading.Event())
    actions = choice.bind(backend)
    assert len(actions) == 1 and actions[0].args["runtime_id"] == [1, 2]


def test_planner_can_propose_new_keyboard_chords_instead_of_a_seven_key_menu():
    p = planner(response("keys", args={"keys": ["ctrl", "shift", "p"]}))
    choice = p.plan(GoalContext.from_text("Show this app's command palette"), observation(), (), [], threading.Event())
    assert dict(choice.intent.args) == {"keys": ["ctrl", "shift", "p"]}


def test_planner_generates_content_for_a_new_goal_and_keeps_literal_payload_local():
    captured = []
    state = observation()
    p = planner(response("type_text", "c1", {"text_ref": 1}), captured)
    choice = p.plan(GoalContext.from_text('Enter "private exact content" in the search field'), state, (), [], threading.Event())
    assert choice.intent.args["text"] == "private exact content"
    assert "private exact content" not in json.dumps(captured)
    generated = planner(response("type_text", "c1", {"text": "Newly generated useful text"}))
    decision = generated.plan(GoalContext.from_text("Write a useful one-line greeting"), state, (), [], threading.Event())
    assert decision.intent.args["text"] == "Newly generated useful text"


def test_planner_resolves_any_discovered_app_reference():
    entries = (app("Zeta Scientific Studio", "zeta"),)
    p = planner(response("open_app", "a0"))
    choice = p.plan(GoalContext.from_text("Launch my scientific studio"), Observation(), entries, [], threading.Event())
    assert choice.intent.args["app"] == "Zeta Scientific Studio"


def test_public_frame_exposes_loading_and_coverage_without_field_values():
    state = Observation(10, "Loading", interaction_ready=False, coverage={"visited": 1, "truncated": False},
                        notes=["Client content has not loaded"], controls=[{
                            "type": "Edit", "name": "Search", "value": "private field contents", "runtime_id": [1]}])
    frame = planning().PlanningFrame(state, (), []).public(GoalContext.from_text("Find the requested destination"))
    assert frame.get("interaction_ready") is False
    assert frame.get("coverage") == state.coverage and frame.get("notes") == state.notes
    assert "private field contents" not in json.dumps(frame)


@pytest.mark.parametrize("model", ["deepseek-v4.1-flash", "anything-paid", "", "auto"])
def test_paid_or_ambiguous_model_routes_are_refused_before_http(model):
    with pytest.raises(AutomationError, match="free"):
        planning().TokenHarborPlanner("test-key", model=model)


def test_missing_key_does_not_fall_back_or_make_a_request():
    requests = []
    p = planning().TokenHarborPlanner("", client=httpx.Client(transport=httpx.MockTransport(
        lambda req: requests.append(req) or httpx.Response(200))))
    with pytest.raises(AutomationError, match="key|credential"):
        p.plan(GoalContext.from_text("Do a new task"), Observation(), (), [], threading.Event())
    assert not requests


@pytest.mark.parametrize("proposal", [
    response("click", "c999"), response("open_app", "a999"),
    response("run_shell", args={"code": "anything"}),
    response("click", "c0", {"label": "invented target"}),
    response("keys", args={"keys": ["win", "r"]}),
    response("type_text", "c0", {"text": "wrong noneditable target"}),
    response("type_text", "c1", {"text_ref": 99}),
    response("mkdir", args={"path": "D:/Local/test", "_pid": 22}),
])
def test_ungrounded_targets_unsafe_tools_and_internal_arguments_are_refused(proposal):
    p = planner(proposal)
    with pytest.raises(AutomationError):
        p.plan(GoalContext.from_text("Finish the task"), observation(), (), [], threading.Event())


def test_completion_requires_real_current_evidence_and_no_remaining_steps():
    p = planner({"status": "complete", "remaining": [], "evidence": ["l0"]})
    state = Observation(10, "Work app", landmarks=[{"name": "Planning board", "role": "heading", "runtime_id": [9]}])
    decision = p.plan(GoalContext.from_text("Go to Planning board"), state, (), [], threading.Event())
    assert decision.complete
    for proposal in ({"status": "complete", "remaining": [], "evidence": ["l99"]},
                     {"status": "complete", "remaining": ["Save"], "evidence": ["l0"]}):
        with pytest.raises(AutomationError):
            planner(proposal).plan(GoalContext.from_text("Go to Planning board"), state, (), [], threading.Event())


def test_private_values_and_body_text_never_enter_planner_requests():
    captured = []
    state = observation()
    state.controls[0].update(value="private-value", body="private-body", text="private-text")
    p = planner(response("click", "c0"), captured)
    p.plan(GoalContext.from_text("Inspect the view"), state, (), [], threading.Event())
    outgoing = json.dumps(captured)
    assert not any(value in outgoing for value in ("private-value", "private-body", "private-text"))


def test_cancellation_after_request_stops_before_returning_action():
    cancelled = threading.Event()
    def handle(req):
        cancelled.set()
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response("click", "c0"))}}]})
    p = planning().TokenHarborPlanner("test-key", client=httpx.Client(transport=httpx.MockTransport(handle)))
    with pytest.raises(Cancelled):
        p.plan(GoalContext.from_text("Inspect view"), observation(), (), [], cancelled)


def test_malformed_response_reports_failure_without_an_action_or_secret_echo():
    p = planning().TokenHarborPlanner("private-api-key", client=httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"choices": [{"message": {"content": "not valid JSON private-api-key"}}]}))))
    with pytest.raises(AutomationError) as error:
        p.plan(GoalContext.from_text("Inspect view"), observation(), (), [], threading.Event())
    assert "private-api-key" not in str(error.value)
