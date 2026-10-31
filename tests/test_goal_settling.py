import threading
from types import SimpleNamespace

import pytest

from flowpilot.engine import GoalRunner
from flowpilot.goals import GoalContext
from flowpilot.models import Observation


class ImmediateCancel:
    def is_set(self):
        return False

    def wait(self, delay):
        return False


@pytest.mark.parametrize("kind", ["invoke", "activate", "select", "expand", "collapse", "visual_click"])
def test_typed_navigation_waits_for_a_stable_client_snapshot(kind):
    snapshots = [Observation(10, "App", controls=[{"name": "Sidebar"}], interaction_ready=True),
                 Observation(10, "App", landmarks=[{"name": "Loaded page", "role": "heading"}], interaction_ready=True)]
    seen = []
    def observe():
        value = snapshots[min(len(seen), 1)]
        seen.append(value)
        return value
    runner = GoalRunner(SimpleNamespace(observe=observe), None)
    result = runner.observe_ready_goal(GoalContext.from_text("Go to Loaded page"), [{"kind": kind}], ImmediateCancel())
    assert result.landmarks == [{"name": "Loaded page", "role": "heading"}]
    assert len(seen) == 3


def test_initial_observation_does_not_wait_for_an_unrequested_transition():
    observed = []
    backend = SimpleNamespace(observe=lambda: observed.append(True) or Observation(interaction_ready=True))
    GoalRunner(backend, None).observe_ready_goal(GoalContext.from_text("Go to Home"), [], threading.Event())
    assert len(observed) == 1


def test_cold_client_can_load_after_the_old_short_titlebar_wait():
    seen = []
    def observe():
        ready = len(seen) >= 6
        seen.append(ready)
        return Observation(10, "App", interaction_ready=ready,
                           landmarks=[{"name": "Ready", "role": "heading"}] if ready else [])
    runner = GoalRunner(SimpleNamespace(observe=observe), None)
    result = runner.observe_ready_goal(GoalContext.from_text("Go to Ready"), [{"kind": "open_app"}], ImmediateCancel())
    assert result.interaction_ready and len(seen) == 8


def test_observed_loading_is_waited_even_when_no_prior_action_was_issued():
    seen = []
    def observe():
        ready = bool(seen)
        seen.append(ready)
        return Observation(10, "App", interaction_ready=ready)
    result = GoalRunner(SimpleNamespace(observe=observe), None).observe_ready_goal(
        GoalContext.from_text("Go to Ready"), [], ImmediateCancel())
    assert result.interaction_ready and len(seen) >= 2
