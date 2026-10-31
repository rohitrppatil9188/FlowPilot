import json
import threading
from types import SimpleNamespace

import httpx
import pytest
from test_goal_candidates import BindingBackend, observation

from flowpilot.engine import GoalRunner
from flowpilot.goals import GoalCandidates, GoalContext
from flowpilot.journal import TaskJournal
from flowpilot.models import AutomationError, Intent, Observation
from flowpilot.planning import PlannedOperation, TokenHarborPlanner


def test_already_satisfied_goal_completes_the_real_journal_without_model_or_input(tmp_path):
    backend = BindingBackend()
    backend.journal = TaskJournal(tmp_path)
    backend.observe = lambda: Observation(10, "App", landmarks=[{"name": "Board", "role": "heading"}])
    backend.execute = lambda *args: pytest.fail("Already-satisfied goal dispatched input")
    requests = []
    planner = TokenHarborPlanner("fake", client=httpx.Client(transport=httpx.MockTransport(
        lambda request: requests.append(request) or httpx.Response(500))))
    runner = GoalRunner(backend, SimpleNamespace(select_goal=lambda *args: pytest.fail("Unnecessary choice")),
                        source=GoalCandidates(backend, planner))
    assert runner.run(GoalContext.from_text("Go to Board"), threading.Event()) == []
    assert not requests
    assert backend.journal.load(runner.task_id)["status"] == "complete"


def test_current_but_unrelated_planner_reference_cannot_complete_real_journal(tmp_path):
    backend = BindingBackend()
    backend.journal = TaskJournal(tmp_path)
    backend.observe = lambda: Observation(10, "App", landmarks=[{"name": "Unrelated", "role": "heading"}])
    proposal = {"status": "complete", "remaining": [], "evidence": ["l0"]}
    planner = TokenHarborPlanner("fake", client=httpx.Client(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(proposal)}}]}))))
    runner = GoalRunner(backend, SimpleNamespace(select_goal=lambda *args: None), source=GoalCandidates(backend, planner))
    with pytest.raises(AutomationError, match="requirements|unverified|remaining"):
        runner.run(GoalContext.from_text("Go to Board"), threading.Event())
    assert backend.journal.load(runner.task_id)["status"] != "complete"


def test_remaining_proposal_survives_the_actual_candidate_layer():
    backend = BindingBackend()
    state = observation()
    planner = SimpleNamespace(plan=lambda *args: PlannedOperation(Intent("click", {"label": "Apply"}), state,
                                                                 remaining=("Save the output",)))
    source = GoalCandidates(backend, planner)
    source.generate(GoalContext.from_text("Inspect the app and save the output"), state)
    assert source.remaining == ("Save the output",)
