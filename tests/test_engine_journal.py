import json
import threading

import pytest
from test_capabilities import BoundBackend, DecisionSelector

from flowpilot.engine import Engine, GoalRunner
from flowpilot.goals import GoalContext
from flowpilot.journal import TaskJournal
from flowpilot.models import Action, AutomationError, Intent, Plan, Result


def test_engine_persists_dispatch_before_input_and_verified_receipt_before_completion(tmp_path):
    backend = BoundBackend([Action("a", "wait", {"seconds": 0}, "Wait")])
    backend.journal = TaskJournal(tmp_path / "tasks")
    actual = backend.execute

    def execute(action, cancel):
        record = json.loads(next(backend.journal.root.glob("*.json")).read_text())
        assert record["steps"]["0"]["status"] == "dispatched"
        return actual(action, cancel)

    backend.execute = execute
    engine = Engine(backend, DecisionSelector())
    engine.run(Plan("wait", (Intent("wait", {"seconds": 0}),)), threading.Event())
    state = backend.journal.load(engine.task_id)
    assert state["status"] == "complete" and state["steps"]["0"]["status"] == "verified"


def test_unverifiable_send_is_checkpointed_uncertain_and_not_resumed(tmp_path):
    backend = BoundBackend([Action("a", "send_message", {"text": "private draft"}, "Send")])
    backend.journal = TaskJournal(tmp_path / "tasks")
    backend.execute = lambda action, cancel: Result(False, "Outcome unknown")
    engine = Engine(backend, DecisionSelector(), confirm=lambda action, reason: True)
    plan = Plan("send", (Intent("send_message", {"text": "private draft"}),))
    with pytest.raises(AutomationError, match="not verified"):
        engine.run(plan, threading.Event())
    assert backend.journal.load(engine.task_id)["steps"]["0"]["status"] == "uncertain"
    with pytest.raises(AutomationError, match="uncertain|replay"):
        engine.run(plan, threading.Event(), resume_task_id=engine.task_id)


def test_receipt_persistence_failure_prevents_dispatch(tmp_path, monkeypatch):
    backend = BoundBackend([Action("a", "wait", {"seconds": 0}, "Wait")])
    backend.journal = TaskJournal(tmp_path / "tasks")
    actual = backend.journal.dispatched

    def fail(task, index):
        raise AutomationError("Cannot persist dispatch")

    monkeypatch.setattr(backend.journal, "dispatched", fail)
    with pytest.raises(AutomationError, match="persist dispatch"):
        Engine(backend, DecisionSelector()).run(Plan("wait", (Intent("wait", {"seconds": 0}),)), threading.Event())
    assert backend.executed == []
    monkeypatch.setattr(backend.journal, "dispatched", actual)


def test_resume_checks_completed_step_and_runs_only_the_remaining_step(tmp_path):
    actions = [Action("a", "wait", {"seconds": 0}, "Wait")]
    backend = BoundBackend(actions)
    backend.journal = TaskJournal(tmp_path / "tasks")
    plan = Plan("two waits", (Intent("wait", {"seconds": 0}), Intent("wait", {"seconds": 0})))
    task = backend.journal.begin(plan)
    backend.journal.prepared(task, 0, actions[0])
    backend.journal.dispatched(task, 0)
    backend.journal.verified(task, 0)
    checks = []
    backend.recheck_checkpoint = lambda intent, stored: checks.append(stored["index"]) or True
    Engine(backend, DecisionSelector()).run(plan, threading.Event(), resume_task_id=task)
    assert checks == [0] and len(backend.executed) == 1


def test_flexible_runner_also_records_side_effects_without_saving_literal_goal(tmp_path):
    backend = BoundBackend([Action("a", "wait", {"seconds": 0}, "Wait")])
    backend.journal = TaskJournal(tmp_path / "tasks")

    class Selector:
        def __init__(self):
            self.calls = 0

        def select_goal(self, goal, observation, candidates, history, cancel):
            self.calls += 1
            return candidates[0] if self.calls == 1 else Action("done", "goal_done", {}, "Done")

    class Source:
        def generate(self, context, observation, history):
            return backend.actions

    runner = GoalRunner(backend, Selector(), source=Source())
    with pytest.raises(AutomationError, match="unverified"):
        runner.run(GoalContext.from_text('Please wait for "private literal"'), threading.Event())
    state = backend.journal.load(runner.task_id)
    assert state["status"] != "complete" and state["mode"] == "goal"
    assert state["steps"]["0"]["status"] == "verified"
    assert "private literal" not in next(backend.journal.root.glob("*.json")).read_text()
