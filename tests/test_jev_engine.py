import threading

import httpx
import pytest

from flowpilot.engine import Engine
from flowpilot.jev import DeterministicSelector, JevSelector, SelectionError
from flowpilot.models import Action, Cancelled, Observation, Result
from flowpilot.parser import CommandParser


def selector(answer, status=200, capture=None):
    def handle(request):
        if capture is not None:
            import json

            capture.append(json.loads(request.content))
        return httpx.Response(status, json={"model": "jev-test", "answers": {"action": answer}})

    return JevSelector("private", client=httpx.Client(transport=httpx.MockTransport(handle)))


def test_official_contract():
    body = []
    s = selector(
        {"type": "choice", "choice": "a", "confidence": 0.9, "probabilities": {"a": 0.95, "stop": 0.05}},
        capture=body,
    )
    a = Action("a", "open_app", {"app": "notepad"}, "Open Notepad")
    assert s.select("Open Notepad", Observation(), [a], threading.Event()) == a
    assert body[0]["model"] == "jev-1.14.0"
    assert body[0]["questions"]["action"]["type"] == "choice"
    assert set(body[0]["questions"]["action"]["criteria"]) == {"a", "stop"}


def test_precise_browser_selection_excludes_document_and_field_content():
    body = []
    s = selector({"type": "choice", "choice": "a", "confidence": .9, "probabilities": {"a": .95, "stop": .05}}, capture=body)
    observation = Observation(browser={"title": "Form", "url": "https://example.test", "body": "private-body", "controls": [{"name": "Name", "role": "textbox", "value": "private-value"}]})
    action = Action("a", "browser_fill", {"label": "Name", "text": "known-local-text"}, "Fill Name")
    s.select("Fill Name", observation, [action], threading.Event())
    import json
    outgoing = json.dumps(body)
    assert "private-body" not in outgoing and "private-value" not in outgoing
    assert body[0]["state"]["desktop"]["managed_browser"]["controls"][0]["name"] == "Name"


def test_precise_request_keeps_full_action_arguments_and_redacts_long_window_echo():
    import json
    body = []
    s = selector({"type": "choice", "choice": "a", "confidence": .9, "probabilities": {"a": .95, "stop": .05}}, capture=body)
    payload = "PRIVATE-PAYLOAD-" * 40
    target = "Specific application " + "long-name-" * 25
    action = Action("a", "focus_window", {"target": target, "_goal_payloads": (payload,)}, "Focus app", 42)
    s.select("Focus app", Observation(42, payload), [action], threading.Event())
    assert body[0]["state"]["requested_step"]["args"]["target"] == target
    assert payload[:80] not in json.dumps(body)


def test_precise_control_selection_keeps_target_evidence_and_excludes_unrelated_apps():
    body = []
    s = selector({"type": "choice", "choice": "a", "confidence": .9, "probabilities": {"a": .95, "stop": .05}}, capture=body)
    control = {"name": "New session", "type": "Button", "runtime_id": [80], "rect": [0, 0, 10, 10]}
    observation = Observation(10, "Workbench", windows=[{"hwnd": 10, "title": "Workbench"}, {"hwnd": 20, "title": "Unrelated private project"}], controls=[{"name": "Irrelevant " + str(i), "runtime_id": [i]} for i in range(60)] + [control])
    action = Action("a", "click", {**control, "label": "New session", "scope": "Recent sessions", "_scope_context": [{"name": "Recent sessions", "type": "Group"}]}, "Click New session", 10)
    s.select("Click", observation, [action], threading.Event())
    desktop = body[0]["state"]["desktop"]
    assert [w["hwnd"] for w in desktop["windows"]] == [10]
    assert [c["name"] for c in desktop["controls"]] == ["New session"]
    assert desktop["controls"][0]["containers"] == [{"name": "Recent sessions", "type": "Group"}]
    assert "Unrelated private project" not in str(body)


def test_send_selection_keeps_composer_bindings_but_not_message_text():
    body = []
    s = selector({"type": "choice", "choice": "a", "confidence": .9, "probabilities": {"a": .95, "stop": .05}}, capture=body)
    action = Action("a", "send_message", {"text": "private exact prompt", "_editor": {"name": "Prompt", "type": "Edit", "runtime_id": [1]}, "_send_button": {"name": "Send", "type": "Button", "runtime_id": [2]}}, "Send approved message", 10)
    s.select("Send", Observation(10, "Workbench"), [action], threading.Event())
    assert {c["name"] for c in body[0]["state"]["desktop"]["controls"]} == {"Prompt", "Send"}
    assert "private exact prompt" not in str(body)


def test_browser_step_observes_managed_page_without_native_foreground():
    from types import SimpleNamespace

    from flowpilot.backend import WindowsBackend
    from flowpilot.models import Intent

    backend = WindowsBackend.__new__(WindowsBackend)

    def forbidden():
        pytest.fail("A managed browser step must observe its own DOM, not another desktop app")

    page = {
        "url": "http://localhost/fixture",
        "title": "Fixture",
        "controls": [{"role": "textbox", "name": "Project"}],
    }
    backend.native = SimpleNamespace(observe=forbidden)
    backend.browser_mode = "managed"
    backend.browser = SimpleNamespace(observe=lambda **kwargs: page, page=SimpleNamespace(url=page["url"]))
    observation = backend.observe_for(Intent("browser_fill", {"label": "Project", "text": "private value"}))
    assert observation.for_jev()["managed_browser"] == page
    assert observation.foreground == 0 and observation.windows == []


def test_engine_uses_step_specific_observation():
    class Specific(Backend):
        def observe_for(self, step):
            self.observed_kind = step.kind
            return Observation(title="Step-specific state")

        def observe(self):
            pytest.fail("Generic observation used despite step-specific support")

    backend = Specific()
    Engine(backend, DeterministicSelector()).run(CommandParser().parse("Wait 0 seconds"), threading.Event())
    assert backend.observed_kind == "wait"


@pytest.mark.parametrize("choice,confidence", [("invented", 0.99), ("stop", 0.99), ("a", 0.2)])
def test_rejects_untrusted_selection(choice, confidence):
    with pytest.raises(SelectionError):
        selector(
            {
                "type": "choice",
                "choice": choice,
                "confidence": confidence,
                "probabilities": {"a": 0.8, "stop": 0.2},
            }
        ).select("Open", Observation(), [Action("a", "open_app", {}, "open")], threading.Event())


def test_auth_error_does_not_expose_credentials():
    with pytest.raises(SelectionError, match="401"):
        selector({}, status=401).select(
            "Open", Observation(), [Action("a", "open_app", {}, "open")], threading.Event()
        )


class Backend:
    def __init__(self, result=Result(True, "verified")):
        self.executed = []
        self.result = result

    def observe(self):
        return Observation()

    def candidates(self, step, observation):
        return [Action("a", step.kind, step.args, step.kind)]

    def execute(self, action, cancel):
        self.executed.append(action)
        return self.result

    def validate(self, action):
        pass


def test_confirmation_denial_stops_before_mutation():
    b = Backend()
    events = []
    e = Engine(b, DeterministicSelector(), confirm=lambda a, r: False, emit=events.append)
    with pytest.raises(Cancelled):
        e.run(CommandParser().parse("write hello"), threading.Event())
    assert not b.executed


def test_unverified_action_stops_sequence():
    b = Backend(Result(False, "input dispatched, effect unknown"))
    with pytest.raises(RuntimeError, match="not verified"):
        Engine(b, DeterministicSelector(), confirm=lambda a, r: True).run(
            CommandParser().parse("Open Notepad and write hello"), threading.Event()
        )
    assert len(b.executed) == 1


def test_cancelled_plan_has_no_actions():
    b = Backend()
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(Cancelled):
        Engine(b, DeterministicSelector()).run(CommandParser().parse("Open Notepad"), cancel)
    assert not b.executed


def test_unavailable_later_app_is_rejected_before_any_launch():
    class MissingApp(Backend):
        def preflight(self, plan):
            raise RuntimeError("Application is not installed")

    b = MissingApp()
    with pytest.raises(RuntimeError, match="not installed"):
        Engine(b, DeterministicSelector()).run(
            CommandParser().parse("Open Notepad and open Missing app"), threading.Event()
        )
    assert not b.executed


def test_typing_failure_is_not_retried():
    class Fail(Backend):
        def execute(self, a, cancel):
            self.executed.append(a)
            raise RuntimeError("partial input")

    b = Fail()
    with pytest.raises(RuntimeError):
        Engine(b, DeterministicSelector(), confirm=lambda a, r: True).run(
            CommandParser().parse("write hello"), threading.Event()
        )
    assert len(b.executed) == 1


def test_loading_controls_are_reobserved_before_any_action():
    from flowpilot.models import NoAvailableControl

    class Loading(Backend):
        reads = 0

        def candidates(self, step, observation):
            self.reads += 1
            if self.reads < 3:
                raise NoAvailableControl("Application still loading")
            return super().candidates(step, observation)

    backend = Loading()
    Engine(backend, DeterministicSelector(), confirm=lambda a, r: True).run(CommandParser().parse('Write "hi"'), threading.Event())
    assert backend.reads == 3 and len(backend.executed) == 1


def test_missing_control_readiness_wait_is_bounded_and_has_no_effects():
    class Missing(Backend):
        reads = 0

        def candidates(self, step, observation):
            self.reads += 1
            return []

    backend = Missing()
    with pytest.raises(Exception, match="available action"):
        Engine(backend, DeterministicSelector()).run(CommandParser().parse("Click Missing"), threading.Event())
    assert backend.reads == 4 and not backend.executed
