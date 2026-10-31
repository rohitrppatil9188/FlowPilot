import threading

import pytest

from flowpilot.backend import WindowsBackend
from flowpilot.engine import Engine
from flowpilot.models import Action, AutomationError, Cancelled, Intent, Observation, Plan, Result


class BoundBackend:
    direct_action = WindowsBackend.__dict__.get("direct_action", lambda self, step, candidates: None)

    def __init__(self, candidates):
        self.actions = candidates
        self.executed = []
        self.validated = []

    def observe(self):
        return Observation()

    def candidates(self, step, observation):
        return self.actions

    def validate(self, action):
        self.validated.append(action)

    def execute(self, action, cancel):
        self.executed.append(action)
        return Result(True, "State verified")


class DecisionSelector:
    def __init__(self):
        self.requests = 0

    def select(self, command, observation, candidates, cancel):
        self.requests += 1
        return candidates[-1]


@pytest.mark.parametrize("kind,args", [
    ("open_app", {"app": "Discovered app", "_app_id": "installed"}),
    ("focus_window", {"target": "current window"}),
    ("maximize_window", {"target": "current window"}),
    ("open_path", {"path": "D:/Local"}),
    ("browse", {"url": "https://example.com"}),
    ("volume", {"level": 20}),
    ("type_text", {"text": "local supplied text"}),
    ("click", {"label": "Bound control", "runtime_id": [1]}),
])
def test_unique_precise_capability_needs_no_model_request(kind, args):
    backend = BoundBackend([Action("a", kind, args, "Bound action")])
    selector = DecisionSelector()
    result = Engine(backend, selector, confirm=lambda action, reason: True).run(
        Plan("precise", (Intent(kind, args),)), threading.Event()
    )
    assert result[0].verified and selector.requests == 0
    assert len(backend.validated) == 2 and len(backend.executed) == 1


def test_multiple_choices_still_require_decision():
    actions = [Action(str(i), "open_app", {"app": "Shared name", "_ambiguous": True}, str(i)) for i in range(2)]
    backend, selector = BoundBackend(actions), DecisionSelector()
    Engine(backend, selector, confirm=lambda action, reason: True).run(
        Plan("open", (Intent("open_app", {"app": "Shared name"}),)), threading.Event()
    )
    assert selector.requests == 1 and backend.executed == [actions[1]]


def test_local_routing_preserves_exact_sensitive_approval_and_cancellation():
    backend = BoundBackend([Action("a", "type_text", {"text": "draft"}, "Enter draft")])
    selector = DecisionSelector()
    with pytest.raises(Cancelled):
        Engine(backend, selector).run(Plan("type", (Intent("type_text", {"text": "draft"}),)), threading.Event())
    assert selector.requests == 0 and not backend.executed


def test_unknown_capability_cannot_silently_bypass_the_selector():
    backend = BoundBackend([Action("a", "custom_unknown", {}, "Unknown")])
    selector = DecisionSelector()
    Engine(backend, selector).run(Plan("unknown", (Intent("custom_unknown", {}),)), threading.Event())
    assert selector.requests == 1


def test_wrong_kind_cannot_be_selected_as_a_unique_capability():
    backend = BoundBackend([Action("a", "delete", {"path": "document"}, "Delete")])
    step = Intent("open_app", {"app": "Editor"})
    with pytest.raises(AutomationError):
        Engine(backend, DecisionSelector(), confirm=lambda action, reason: True).run(Plan("open", (step,)), threading.Event())
    assert not backend.executed
