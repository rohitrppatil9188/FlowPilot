import json
import threading
from types import SimpleNamespace

import httpx
from test_goal_candidates import BindingBackend, observation

from flowpilot.engine import GoalRunner
from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.models import Observation, Result
from flowpilot.planning import TokenHarborPlanner


def test_single_planned_operation_binds_executes_verifies_and_reobserves_without_second_model_choice():
    responses = iter([
        {"status": "action", "remaining": ["Reach the panel"],
         "operation": {"kind": "click", "target": "c0", "args": {}}},
        {"status": "complete", "remaining": [], "evidence": ["l0", "h0"]},
    ])
    def handle(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(next(responses))}}]})
    planner = TokenHarborPlanner("test-key", client=httpx.Client(transport=httpx.MockTransport(handle)))
    backend = BindingBackend()
    states = iter([observation(), Observation(10, "New panel", landmarks=[{"name": "Panel", "role": "heading"}])])
    backend.observe = lambda: next(states)
    backend.validated, backend.executed = [], []
    backend.validate = lambda a: backend.validated.append(a)
    backend.execute = lambda a, cancel: backend.executed.append(a) or Result(True, "New panel state observed")
    source = GoalCandidates(backend, planner)
    events = []
    selector = SimpleNamespace(select_goal=lambda *args: (_ for _ in ()).throw(AssertionError("Redundant model choice")))
    results = GoalRunner(backend, selector, confirm=lambda *args: True, emit=events.append, source=source).run(
        GoalContext.from_text("Go to the panel"), threading.Event())
    assert len(backend.executed) == 1 and len(backend.validated) == 2
    assert len(results) == 1 and results[0].verified
    assert events[-1]["status"] == "complete"


def test_current_heading_can_support_an_already_satisfied_goal_without_repeating_input():
    planner = TokenHarborPlanner("test-key", client=httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(
            {"status": "complete", "remaining": [], "evidence": ["l0"]})}}]}))))
    backend = BindingBackend()
    backend.observe = lambda: Observation(10, "Panel", landmarks=[{"name": "Panel", "role": "heading"}])
    backend.execute = lambda *args: (_ for _ in ()).throw(AssertionError("Should not repeat input"))
    selector = SimpleNamespace(select_goal=lambda *args: None)
    events = []
    results = GoalRunner(backend, selector, source=GoalCandidates(backend, planner), emit=events.append).run(
        GoalContext.from_text("Go to Panel"), threading.Event())
    assert results == [] and events[-1]["status"] == "complete"
