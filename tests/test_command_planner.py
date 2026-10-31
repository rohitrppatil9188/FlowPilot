import importlib
import importlib.util
import json
import threading
from copy import deepcopy

import pytest

from flowpilot.models import AutomationError, Cancelled
from flowpilot.planner_runtime import PlannerRuntime


def component():
    assert importlib.util.find_spec("flowpilot.command_planner") is not None, "Automatic command planner is missing"
    return importlib.import_module("flowpilot.command_planner")


class Client:
    last_model = "owned-test-model"

    def __init__(self, requests):
        self.requests, self.payloads = list(requests), []
        self.finished = False

    def begin_task(self, goal, cancel):
        self.goal = goal

    def propose(self, state, cancel):
        self.payloads.append(deepcopy(state))
        return self.requests.pop(0)

    def finish_task(self):
        self.finished = True

    def warmup(self, cancel):
        pass


def owned_runtime():
    from test_planner_bridge import Backend, Selector

    backend, selector, events = Backend(), Selector(), []
    backend.read_requirement = lambda requirement: requirement.kind == "open_app"

    def execute(action, cancel):
        from flowpilot.models import Result

        backend.executed.append(action)
        backend.state.landmarks = [{"name": "Alpha", "role": "heading", "runtime_id": [50, 1]}]
        return Result(True, "Accepted", operation="invoke", evidence_class="operation", effect_verified=False)

    backend.execute = execute
    return PlannerRuntime(backend, selector, emit=events.append, require_approval=False,
                          observe=lambda app, query: deepcopy(backend.state)), backend, selector, events


def sequence():
    return [
        {"op": "interpret", "requirements": [
            {"id": "r0", "kind": "open_app", "expected": "Owned unfamiliar app", "persistent": False},
            {"id": "r1", "kind": "visit", "expected": "Alpha", "persistent": True}]},
        {"op": "observe", "app": "Owned unfamiliar app", "query": "Alpha"},
        {"op": "act", "step": "Invoke the observed Alpha destination", "operations": [
            {"kind": "invoke", "target": "c0", "args": {}}], "requirement": "r1",
         "outcome": {"kind": "visit", "expected": "Alpha"}},
    ]


def test_single_submission_runs_observe_select_execute_verify_without_chat_steps():
    mod = component()
    runtime, backend, selector, events = owned_runtime()
    client = Client(sequence())
    result = mod.CommandPlanner(runtime, client, emit=events.append).run(
        "Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert result["status"] == "complete"
    assert len(backend.executed) == 1 and len(selector.calls) == 1
    assert not result["progress"]["remaining"]
    assert runtime.session is None and client.finished
    assert len(client.payloads) == 3
    assert any(e.get("phase") == "planner" for e in events)
    assert any(e.get("phase") == "command_total" for e in events)


@pytest.mark.parametrize("proposal", [
    {"op": "start", "goal": "Different goal", "authorized_mkdir": ["D:\\outside"]},
    {"op": "observe", "app": "Owned unfamiliar app", "session": "forged"},
    {"op": "act", "frame": "forged", "step": "Use stale ref", "operations": []},
])
def test_model_cannot_supply_session_frame_goal_or_path_authority(proposal):
    mod = component()
    runtime, backend, _, _ = owned_runtime()
    with pytest.raises(AutomationError, match="authority|request|operation|fields"):
        mod.CommandPlanner(runtime, Client([proposal])).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert not backend.executed and runtime.session is None


def test_model_claim_cannot_complete_unmet_original_goal():
    mod = component()
    runtime, backend, _, _ = owned_runtime()
    with pytest.raises(AutomationError, match="unverified|unfinished|remaining"):
        mod.CommandPlanner(runtime, Client([{"op": "complete"}])).run(
            "Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert not backend.executed and runtime.session is None


def test_observation_is_required_before_proposed_input():
    mod = component()
    runtime, backend, _, _ = owned_runtime()
    client = Client([sequence()[-1]])
    with pytest.raises(AutomationError, match="observ|frame"):
        mod.CommandPlanner(runtime, client).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert not backend.executed


def test_malformed_proposal_is_reported_without_input_or_leaked_authority():
    mod = component()
    runtime, backend, _, _ = owned_runtime()
    with pytest.raises(AutomationError, match="request|structured"):
        mod.CommandPlanner(runtime, Client([[]])).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert not backend.executed and runtime.session is None


def test_malformed_choices_are_rejected_by_runtime_not_diagnostic_serialization():
    mod = component()
    runtime, backend, _, _ = owned_runtime()
    requests = [*sequence()[:2], {"op": "act", "step": "Invalid choices", "operations": None}]
    with pytest.raises(AutomationError, match="bounded|operation|choices"):
        mod.CommandPlanner(runtime, Client(requests)).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert not backend.executed


def test_cancellation_prevents_next_proposal_and_revokes_session():
    mod = component()
    runtime, backend, _, _ = owned_runtime()
    cancel = threading.Event()

    class CancellingClient(Client):
        def propose(self, state, cancel):
            cancel.set()
            return sequence()[-1]

    with pytest.raises(Cancelled):
        mod.CommandPlanner(runtime, CancellingClient([])).run("Open Owned unfamiliar app and go to Alpha", cancel)
    assert not backend.executed and runtime.session is None


def test_plan_only_client_uses_structured_output_and_keeps_one_thread_per_task(tmp_path):
    mod = component()

    class RPC:
        pid = 123

        def __init__(self):
            self.calls = []
            self.notifications = []

        def request(self, method, params, cancel, **kwargs):
            self.calls.append((method, params))
            if method == "account/read":
                return {"requiresOpenaiAuth": True, "account": {"type": "chatgpt"}}
            if method == "thread/start":
                return {"thread": {"id": "owned-thread"}, "model": "owned-model"}
            if method == "turn/start":
                self.notifications = [
                    {"method": "item/completed", "params": {"threadId": "owned-thread", "item": {
                        "type": "agentMessage", "text": json.dumps({"request": {"op": "observe", "app": "Owned unfamiliar app", "query": ""}})}}},
                    {"method": "turn/completed", "params": {"threadId": "owned-thread", "turn": {"id": "turn", "status": "completed"}}},
                ]
                return {"turn": {"id": "turn"}}
            return {}

        def next_notification(self, cancel, **kwargs):
            return self.notifications.pop(0)

        def close(self):
            pass

    rpc = RPC()
    client = mod.CodexPlannerClient(rpc, workspace=tmp_path, effort="low")
    client.begin_task("Open Owned unfamiliar app", threading.Event())
    for _ in range(2):
        assert client.propose({"status": "observed"}, threading.Event())["op"] == "observe"
    assert sum(method == "thread/start" for method, _ in rpc.calls) == 1
    starts = [params for method, params in rpc.calls if method == "thread/start"]
    assert starts[0]["sandbox"] == "read-only" and starts[0]["ephemeral"] is True
    assert starts[0]["config"]["features"]["computer_use"] is False
    turns = [params for method, params in rpc.calls if method == "turn/start"]
    assert all(p["threadId"] == "owned-thread" and p["effort"] == "low" and "outputSchema" in p for p in turns)


def test_dispatcher_reuses_one_planner_client_across_submitted_commands():
    from types import SimpleNamespace

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    client, created = Client(sequence() + sequence()), []

    def factory(config):
        created.append(config)
        return client

    dispatcher = mod.CodexCommandDispatcher(runtime, SimpleNamespace(), client_factory=factory)
    for _ in range(2):
        backend.state.landmarks = []
        assert dispatcher.run("Open Owned unfamiliar app and go to Alpha", threading.Event())["status"] == "complete"
    assert len(created) == 1 and len(backend.executed) == 2


def test_native_structured_action_has_required_choices_and_decodes_generic_arguments(tmp_path):
    mod = component()

    class RPC:
        pid = 1

        def request(self, method, params, cancel, **kwargs):
            return {"turn": {"id": "owned-turn"}}

        def next_notification(self, cancel, **kwargs):
            return self.events.pop(0)

    rpc = RPC()
    client = mod.CodexPlannerClient(rpc, workspace=tmp_path)
    client.thread_id = "owned-thread"
    for operations in ([{"kind": "invoke", "target": "c0", "args_json": "{}"}], []):
        payload = {"request": {"op": "act", "step": "Invoke the observed destination", "operations": operations,
                               "requirement": None, "outcome_json": None}}
        rpc.events = [
            {"method": "item/completed", "params": {"threadId": "owned-thread", "item": {
                "type": "agentMessage", "text": json.dumps(payload)}}},
            {"method": "turn/completed", "params": {"threadId": "owned-thread", "turn": {
                "id": "owned-turn", "status": "completed"}}},
        ]
        if operations:
            reply = client.propose({}, threading.Event())
            assert reply["operations"] == [{"kind": "invoke", "target": "c0", "args": {}}]
            assert "requirement" not in reply and "outcome_json" not in reply
        else:
            with pytest.raises(AutomationError, match="structured|choices|JSON"):
                client.propose({}, threading.Event())


@pytest.mark.parametrize("failures", [1, 3])
def test_invalid_planner_format_gets_bounded_correction_before_any_input(failures):
    mod = component()
    runtime, backend, _, _ = owned_runtime()

    class CorrectingClient(Client):
        attempts = 0

        def propose(self, state, cancel):
            self.attempts += 1
            if self.attempts <= failures:
                assert not backend.executed
                raise mod.InvalidProposal("Missing concrete operation choices")
            if self.attempts == failures + 1:
                assert "proposal_error" in state
            return super().propose(state, cancel)

    client = CorrectingClient(sequence())
    if failures == 1:
        assert mod.CommandPlanner(runtime, client).run("Open Owned unfamiliar app and go to Alpha", threading.Event())["status"] == "complete"
        assert len(backend.executed) == 1
    else:
        with pytest.raises(mod.InvalidProposal):
            mod.CommandPlanner(runtime, client).run("Open Owned unfamiliar app and go to Alpha", threading.Event())
        assert client.attempts == 3 and not backend.executed and runtime.session is None
