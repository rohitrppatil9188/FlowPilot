"""Recover only pre-dispatch observation drift; never replay application input."""

import threading
from types import SimpleNamespace

import pytest

from flowpilot import models
from flowpilot.engine import Engine, GoalRunner
from flowpilot.goals import GoalContext
from flowpilot.journal import TaskJournal
from flowpilot.models import Action, AutomationError, Intent, Observation, Plan, Result


class ChangingWindow:
    def __init__(self, tmp_path, *, always_stale=False, dispatch_error=False):
        self.title = "Loading"
        self.reads = 0
        self.executed = []
        self.always_stale = always_stale
        self.dispatch_error = dispatch_error
        self.journal = TaskJournal(tmp_path / "tasks")

    def observe(self):
        self.reads += 1
        return Observation(10, self.title)

    def candidates(self, intent, observation):
        return [Action("current", "click", {"label": "Navigate", "_title": observation.title},
                       "Navigate in current window", 10)]

    def validate(self, action):
        if self.always_stale or action.args["_title"] != self.title:
            stale = getattr(models, "StaleBinding", AutomationError)
            raise stale("Window title changed before dispatch")

    def execute(self, action, cancel):
        self.executed.append(action)
        if self.dispatch_error:
            stale = getattr(models, "StaleBinding", AutomationError)
            raise stale("Identity changed at dispatch boundary")
        return Result(True, "Invoke accepted", operation="invoke", evidence_class="operation", effect_verified=False)


def run(runner_kind, backend, reviews, *, change_during_review=True, cancel=None):
    cancel = cancel or threading.Event()

    def review(action, reason):
        reviews.append(action.args["_title"])
        if change_during_review:
            backend.title = "Ready"
        return True

    if runner_kind == "precise":
        runner = Engine(backend, SimpleNamespace(select=lambda goal, obs, actions, cancel: actions[0]),
                        confirm=review)
        return runner, lambda: runner.run(Plan("Navigate", (Intent("click", {"label": "Navigate"}),)), cancel)

    def select(goal, observation, actions, history, cancel):
        return Action("done", "goal_done", {}, "Done") if history else actions[0]

    source = SimpleNamespace(generate=lambda context, obs, history: backend.candidates(None, obs))
    runner = GoalRunner(backend, SimpleNamespace(select_goal=select), confirm=review, source=source)
    return runner, lambda: runner.run(GoalContext.from_text("Click Navigate"), cancel)


@pytest.mark.parametrize("mode", ["precise", "goal"])
def test_title_drift_during_review_reobserves_and_reapproves_without_replaying_input(tmp_path, mode):
    backend, reviews = ChangingWindow(tmp_path), []
    runner, execute = run(mode, backend, reviews)
    result = execute()
    assert len(result) == 1 and result[0].verified
    assert reviews == ["Loading", "Ready"]
    assert [a.args["_title"] for a in backend.executed] == ["Ready"]
    state = backend.journal.load(runner.task_id)
    assert state["status"] == "complete"
    assert list(state["steps"]) == ["0"]


@pytest.mark.parametrize("mode", ["precise", "goal"])
def test_persistent_binding_drift_is_bounded_before_any_input(tmp_path, mode):
    backend, reviews = ChangingWindow(tmp_path, always_stale=True), []
    _, execute = run(mode, backend, reviews)
    with pytest.raises(AutomationError, match="changed"):
        execute()
    assert backend.reads == 2
    assert backend.executed == [] and reviews == []


@pytest.mark.parametrize("mode", ["precise", "goal"])
def test_binding_error_after_dispatch_is_never_reselected_or_replayed(tmp_path, mode):
    backend, reviews = ChangingWindow(tmp_path, dispatch_error=True), []
    runner, execute = run(mode, backend, reviews, change_during_review=False)
    with pytest.raises(AutomationError, match="dispatch"):
        execute()
    assert backend.reads == 1 and len(backend.executed) == 1
    assert backend.journal.load(runner.task_id)["steps"]["0"]["status"] == "uncertain"


@pytest.mark.parametrize("mode", ["precise", "goal"])
def test_password_or_safety_error_does_not_enter_binding_recovery(tmp_path, mode):
    backend, reviews = ChangingWindow(tmp_path), []

    def refuse(action):
        raise AutomationError("Password input is excluded")

    backend.validate = refuse
    _, execute = run(mode, backend, reviews)
    with pytest.raises(AutomationError, match="Password"):
        execute()
    assert backend.reads == 1 and backend.executed == []


def test_backend_classifies_title_drift_but_refuses_a_reused_process_handle(monkeypatch):
    import win32process

    from flowpilot.backend import WindowsBackend

    backend = WindowsBackend.__new__(WindowsBackend)
    backend.native = SimpleNamespace(ensure_safe=lambda hwnd: None,
                                    gui=SimpleNamespace(GetWindowText=lambda hwnd: "Ready"))
    pid = [20]
    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, pid[0]))
    action = Action("a", "click", {"_pid": 20, "_title": "Loading"}, "Navigate", 10)
    with pytest.raises(AutomationError) as changed:
        backend.validate(action)
    assert type(changed.value).__name__ == "StaleBinding"
    pid[0] = 30
    with pytest.raises(AutomationError) as replaced:
        backend.validate(action)
    assert type(replaced.value).__name__ != "StaleBinding"


@pytest.mark.parametrize("mode", ["precise", "goal"])
def test_actual_control_geometry_drift_during_review_gets_a_fresh_binding(tmp_path, mode):
    from flowpilot.native import NativeDesktop

    backend, reviews = ChangingWindow(tmp_path), []
    native = NativeDesktop.__new__(NativeDesktop)
    native.ensure_safe = lambda hwnd: None

    def rectangle():
        left = 100 if backend.title == "Ready" else 10
        return SimpleNamespace(left=left, top=20, right=left + 50, bottom=40)

    control = SimpleNamespace(
        element_info=SimpleNamespace(runtime_id=[7], name="Navigate"), rectangle=rectangle,
        is_visible=lambda: True, is_enabled=lambda: True,
    )
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda **criteria: [control])))

    def candidates(intent, observation):
        rect = rectangle()
        return [Action("current", "click", {"runtime_id": [7], "name": "Navigate", "label": "Navigate",
            "type": "Button", "rect": [rect.left, rect.top, rect.right, rect.bottom],
            "_title": observation.title}, "Navigate", 10)]

    backend.candidates = candidates
    backend.validate = lambda action: native.control(action.args, action.target_hwnd)
    runner, execute = run(mode, backend, reviews)
    assert len(execute()) == 1
    assert reviews == ["Loading", "Ready"]
    assert len(backend.executed) == 1
    assert backend.executed[0].args["rect"] == [100, 20, 150, 40]
    assert backend.journal.load(runner.task_id)["status"] == "complete"
