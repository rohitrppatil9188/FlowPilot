"""Explicit no-approval execution retains validation, cancellation and receipts."""

import threading
from types import SimpleNamespace

import pytest

from flowpilot.config import Config
from flowpilot.engine import Engine, GoalRunner
from flowpilot.goals import GoalContext
from flowpilot.models import Action, AutomationError, Intent, Observation, Plan, Result, StaleBinding


class Backend:
    def __init__(self):
        self.executed, self.validations, self.handovers = [], [], []

    def observe(self):
        return Observation(10, "Owned app", interaction_ready=True)

    def candidates(self, intent, observation):
        name = intent.args.get("label", "First")
        return [Action("bound", "invoke", {"control": {"name": name, "runtime_id": [7]}}, name, 10)]

    def validate(self, action):
        self.validations.append(action)

    def approval_completed(self, action, cancel):
        self.handovers.append(action)

    def execute(self, action, cancel):
        self.executed.append(action)
        return Result(True, "Invocation accepted", operation="invoke", evidence_class="operation", effect_verified=False)


def forbidden_review(*args):
    pytest.fail("An unattended run must not request approval")


def test_user_selected_product_default_has_no_action_approval_prompts():
    assert Config().require_approval is False


def test_loaded_configuration_persists_the_no_prompt_default_without_editing_credentials(monkeypatch):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    monkeypatch.delenv("FLOWPILOT_REQUIRE_APPROVAL", raising=False)
    assert Config.load().require_approval is False
    monkeypatch.setenv("FLOWPILOT_REQUIRE_APPROVAL", "true")
    assert Config.load().require_approval is True


@pytest.mark.parametrize("mode", ["precise", "goal"])
def test_one_prompt_executes_two_actions_without_confirmation_or_review_focus_handover(mode):
    backend, events = Backend(), []
    if mode == "precise":
        runner = Engine(backend, SimpleNamespace(select=lambda goal, obs, options, cancel: options[0]),
                        confirm=forbidden_review, emit=events.append, require_approval=False)
        task = Plan("Click First then click Second", (Intent("invoke", {"label": "First"}),
                                                    Intent("invoke", {"label": "Second"})))
    else:
        source = SimpleNamespace(generate=lambda ctx, obs, history: backend.candidates(
            Intent("invoke", {"label": "First" if not history else "Second"}), obs))
        runner = GoalRunner(backend, SimpleNamespace(select_goal=lambda goal, obs, options, history, cancel: options[0]),
            confirm=forbidden_review, emit=events.append, source=source, require_approval=False)
        task = GoalContext.from_text("Click First then click Second")
    assert len(runner.run(task, threading.Event())) == 2
    assert [a.args["control"]["name"] for a in backend.executed] == ["First", "Second"]
    assert len(backend.validations) == 4 and not backend.handovers
    assert not any(e.get("status") == "confirmation" or e.get("phase") == "review" for e in events)


def test_no_approval_mode_still_refuses_an_invalid_target_without_dispatch():
    backend = Backend()
    backend.validate = lambda action: (_ for _ in ()).throw(AutomationError("Target identity changed"))
    runner = Engine(backend, None, confirm=forbidden_review, require_approval=False)
    with pytest.raises(AutomationError, match="identity"):
        runner.prepare_current(0, threading.Event(), lambda: (backend.candidates(Intent("invoke", {}), None)[0], None))
    assert backend.executed == []


def test_no_approval_mode_refreshes_an_undispatched_stale_control_once():
    backend, choices = Backend(), []
    calls = 0

    def validate(action):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise StaleBinding("Control moved")

    backend.validate = validate
    runner = Engine(backend, None, confirm=forbidden_review, require_approval=False)
    def choose():
        choices.append(True)
        return backend.candidates(Intent("invoke", {}), None)[0], None
    runner.prepare_current(0, threading.Event(), choose)
    assert len(choices) == 2 and calls == 3 and not backend.handovers
