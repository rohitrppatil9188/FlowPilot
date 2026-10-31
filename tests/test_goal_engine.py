import threading
from types import SimpleNamespace

import pytest

from flowpilot.engine import GoalRunner
from flowpilot.models import Action, AutomationError, Cancelled, Observation, Result


class Backend:
    def __init__(self, verified=True):
        self.executed = []
        self.validated = []
        self.verified = verified

    def observe(self):
        return Observation(10, "A real application")

    def validate(self, action):
        self.validated.append(action)

    def execute(self, action, cancel):
        self.executed.append(action)
        return Result(self.verified, "Observed a state change")


class Source:
    action = Action("g0", "click", {"label": "Open"}, "Click Open", 10)

    def generate(self, context, observation, history):
        return [self.action]


class Selector:
    def __init__(self, choices=None):
        self.choices = iter(choices or [Source.action, Action("done", "goal_done", {}, "Done")])
        self.histories = []

    def select_goal(self, goal, observation, candidates, history, cancel):
        assert goal == "Bring up the installed application"
        self.histories.append(list(history))
        return next(self.choices)


def context():
    return SimpleNamespace(public_goal="Bring up the installed application")


def test_goal_mode_preserves_verified_history_without_claiming_an_unproven_goal():
    b, s, events = Backend(), Selector(), []
    with pytest.raises(AutomationError, match="requirements.*unverified"):
        GoalRunner(b, s, confirm=lambda a, r: True, emit=events.append, source=Source()).run(
            context(), threading.Event()
        )
    assert len(b.executed) == 1
    assert len(b.validated) == 2
    assert s.histories[1][0]["verified"] is True
    assert events[-1]["status"] == "partial"


def test_goal_mode_cannot_invent_actions_or_arguments():
    b = Backend()
    s = Selector([Action("g0", "click", {"label": "Delete"}, "Delete", 10)])
    with pytest.raises(AutomationError, match="candidate"):
        GoalRunner(b, s, source=Source()).run(context(), threading.Event())
    assert not b.executed


def test_goal_cancellation_during_confirmation_prevents_execution():
    b, cancel = Backend(), threading.Event()

    def confirm(action, reason):
        cancel.set()
        return True

    with pytest.raises(Cancelled):
        GoalRunner(b, Selector(), confirm=confirm, source=Source()).run(context(), cancel)
    assert not b.executed


def test_goal_unverified_result_stops_before_further_selection():
    b, selector = Backend(verified=False), Selector()
    with pytest.raises(AutomationError, match="verified"):
        GoalRunner(b, selector, confirm=lambda a, r: True, source=Source()).run(context(), threading.Event())
    assert len(b.executed) == 1 and len(selector.histories) == 1


def test_goal_repeated_action_in_unchanged_state_stops_loop():
    b = Backend()
    with pytest.raises(AutomationError, match="repeat"):
        GoalRunner(
            b, Selector([Source.action, Source.action]), confirm=lambda a, r: True, source=Source()
        ).run(context(), threading.Event())
    assert len(b.executed) == 1


def test_repetition_marker_uses_the_owned_snapshot_without_controller_uia_calls():
    calls = []

    def forbidden(hwnd):
        calls.append(hwnd)
        raise AssertionError("UIA fingerprint must not run on the controller apartment")

    backend = SimpleNamespace(native=SimpleNamespace(fingerprint=forbidden))
    runner = GoalRunner(backend, Selector())
    state = Observation(10, "Owned app", controls=[{"name": "Apply", "runtime_id": [1]}])
    first = runner._marker(state)
    assert runner._marker(state) == first
    state.controls.append({"name": "Loaded", "runtime_id": [2]})
    assert runner._marker(state) != first
    assert calls == []


def test_goal_done_without_any_observed_action_is_not_reported_complete():
    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(Backend(), Selector([Action("done", "goal_done", {}, "Done")]), source=Source()).run(
            context(), threading.Event()
        )


def test_after_launch_loading_chrome_is_reobserved_before_next_model_choice():
    launch = Action('launch', 'open_app', {'app': 'Acme'}, 'Open Acme')
    create = Action('create', 'click', {'label': 'New'}, 'Click New', 10)
    b = Backend()
    seen = []

    def observe():
        observation = Observation(10, 'Acme')
        observation.interaction_ready = len(seen) != 1
        if len(seen) >= 2:
            observation.controls = [{'name': 'New', 'type': 'Button'}]
        seen.append(observation)
        return observation

    b.observe = observe
    source = SimpleNamespace(generate=lambda ctx, obs, history: [launch] if not history else [create])

    def select(goal, observation, candidates, history, cancel):
        if not history:
            return launch
        if len(history) == 1:
            assert observation.controls == [{'name': 'New', 'type': 'Button'}], 'model saw loading titlebar'
            return create
        return Action('done', 'goal_done', {}, 'Done')

    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(b, SimpleNamespace(select_goal=select), confirm=lambda *args: True,
                   source=source).run(context(), threading.Event())
    assert [a.kind for a in b.executed] == ['open_app', 'click']
    assert len(seen) == 6  # Loaded client state must settle after launch and click.


def test_cancellation_during_client_readiness_never_replays_launch_or_calls_selector():
    launch = Action('launch', 'open_app', {'app': 'Acme'}, 'Open Acme')
    b, cancel = Backend(), threading.Event()
    calls = []

    def observe():
        observation = Observation(10, 'Acme')
        observation.interaction_ready = False
        if b.executed:
            cancel.set()
        return observation

    b.observe = observe
    selector = SimpleNamespace(select_goal=lambda *args: calls.append(True) or launch)
    with pytest.raises(Cancelled):
        GoalRunner(b, selector, source=SimpleNamespace(generate=lambda *args: [launch])).run(context(), cancel)
    assert b.executed == [launch] and len(calls) == 1


def test_uncertain_scoped_selection_reobserves_and_expands_once_without_input():
    from flowpilot.jev import SelectionError

    b, observations, choices = Backend(), [], []

    def observe():
        observations.append(True)
        return Observation(10, f'Application state {len(observations)}')

    b.observe = observe
    source = SimpleNamespace(filtered_controls=3, expand_controls=False)
    source.generate = lambda ctx, obs, history: [Action('fresh', 'click', {'state': obs.title}, 'Choose', 10)]

    def select(goal, obs, candidates, history, cancel):
        choices.append(obs.title)
        if len(choices) == 1:
            error = SelectionError('insufficient scoped evidence')
            error.reason = 'no_match'
            raise error
        return candidates[0] if not history else Action('done', 'goal_done', {}, 'Done')

    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(b, SimpleNamespace(select_goal=select), source=source,
                   confirm=lambda *args: True).run(context(), threading.Event())
    assert len(b.executed) == 1
    assert b.executed[0].args['state'] == 'Application state 2'
    assert choices == ['Application state 1', 'Application state 2', 'Application state 3']


def test_real_goal_loop_limits_next_click_to_controls_revealed_by_previous_click():
    from flowpilot.goals import GoalContext

    original = [
        {"name": "New", "type": "Button", "runtime_id": [1]},
        {"name": "Background", "type": "Button", "runtime_id": [2]},
    ]
    picker = {"name": "Text File", "type": "ListItem", "runtime_id": [3]}

    class PickerBackend(Backend):
        def observe(self):
            controls = original if not self.executed else [*original, picker]
            return Observation(10, "Editor", controls=controls, interaction_ready=True)

        def candidates(self, intent, observation):
            if intent.kind != "click":
                return []
            return [Action("bound", "click", {**dict(control), "label": control["name"]},
                           "Click " + control["name"], observation.foreground)
                    for control in observation.controls if control["name"] == intent.args["label"]]

    backend, menus = PickerBackend(), []

    def select(goal, observation, candidates, history, cancel):
        menus.append([action.args["label"] for action in candidates if action.kind == "click"])
        if len(history) == 2:
            return Action("done", "goal_done", {}, "Done")
        label = "New" if not history else "Text File"
        return next(action for action in candidates if action.args.get("label") == label)

    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(backend, SimpleNamespace(select_goal=select), confirm=lambda *args: True).run(
            GoalContext.from_text("Create a new document"), threading.Event())
    assert len(backend.executed) == 2
    assert menus[1] == ["Text File"]


def test_user_review_time_does_not_consume_goal_execution_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("flowpilot.engine.time.monotonic", lambda: clock[0])

    def confirm(action, reason):
        clock[0] += 210
        return True

    backend = Backend()
    with pytest.raises(AutomationError, match="unverified"):
        GoalRunner(backend, Selector(), confirm=confirm, source=Source()).run(context(), threading.Event())
    assert len(backend.executed) == 1 and clock[0] == 210


def test_goal_execution_still_stops_when_active_work_exceeds_deadline(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr("flowpilot.engine.time.monotonic", lambda: clock[0])
    backend = Backend()

    def execute(action, cancel):
        backend.executed.append(action)
        clock[0] += 181
        return Result(True, "Observed result")

    backend.execute = execute
    with pytest.raises(AutomationError, match="time limit"):
        GoalRunner(backend, Selector(), confirm=lambda *args: True, source=Source()).run(
            context(), threading.Event())
    assert len(backend.executed) == 1
