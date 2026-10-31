import threading
from types import SimpleNamespace

import pytest

from flowpilot.engine import GoalRunner
from flowpilot.goals import GoalContext
from flowpilot.jev import SelectionError
from flowpilot.models import Action, Observation
from flowpilot.task_state import TaskProgress


@pytest.mark.parametrize("persistent", [False, True])
def test_step_mismatch_refreshes_once_without_dispatch_or_visual_substitution(persistent):
    reads, selections, events, visual = [], [], [], []
    context = GoalContext.from_text("Navigate from Library to Overview")

    def observe():
        reads.append(True)
        return Observation(10, "App", controls=[{
            "name": "Overview", "runtime_id": [len(reads)], "type": "Hyperlink"}])

    def generate(context, state, history):
        return [Action("destination", "invoke", {"control": state.controls[0]}, "Open Overview", 10)]

    def select(goal, state, candidates, history, cancel):
        selections.append(state)
        if len(selections) == 1 or persistent:
            raise SelectionError("Source chosen instead of destination", reason="step_mismatch")
        return candidates[0]

    backend = SimpleNamespace(observe=observe)
    runner = GoalRunner(backend, SimpleNamespace(select_goal=select), emit=events.append,
                        source=SimpleNamespace(generate=generate), require_approval=False)
    runner.progress = TaskProgress.from_goal(context)
    runner.discover_visual = lambda *args: visual.append(True)
    if persistent:
        with pytest.raises(SelectionError, match="Source chosen"):
            runner.select_current_goal(context, [], threading.Event(), 0)
    else:
        action, state = runner.select_current_goal(context, [], threading.Event(), 0)
        assert action.args["control"]["runtime_id"] == [2]
        assert state is selections[-1]
        assert state.task_progress["next_requirement"] == "r0"
    assert len(reads) == len(selections) == 2
    assert len([e for e in events if e["status"] == "recovery"]) == 1
    assert visual == []
