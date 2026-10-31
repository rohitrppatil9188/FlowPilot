"""Release regressions use local state and owned doubles; no live models/input."""

import io
import json
import threading
import time
from types import SimpleNamespace

import pytest

from flowpilot.models import Action, AutomationError, Observation, StaleBinding


def test_native_planner_exports_references_while_retaining_local_literals():
    from test_command_planner import owned_runtime

    from flowpilot.native_planner import FlowPilotToolSession

    runtime, _, _, _ = owned_runtime()
    goal = 'Open Owned unfamiliar app and write "private release fixture"'
    control = FlowPilotToolSession(runtime, goal, threading.Event())
    try:
        exported = control.start()
        assert runtime.session.context.payloads == ("private release fixture",)
        assert "private release fixture" not in json.dumps(exported)
        assert "[quoted text 1]" in exported["original_goal"]
    finally:
        control.close()


def test_legacy_planner_does_not_send_literal_in_task_or_initial_feedback():
    from test_command_planner import Client, owned_runtime

    from flowpilot.command_planner import CommandPlanner

    runtime, _, _, _ = owned_runtime()
    client = Client([{"op": "blocked", "detail": "Owned stop"}])
    with pytest.raises(AutomationError, match="Owned stop"):
        CommandPlanner(runtime, client).run('Write "private release fixture"', threading.Event())
    assert "private release fixture" not in client.goal
    assert "private release fixture" not in json.dumps(client.payloads)


@pytest.mark.parametrize("provider", ["native", "legacy"])
def test_planner_observation_errors_are_redacted_before_clipping(provider):
    from test_command_planner import Client, owned_runtime

    from flowpilot.command_planner import CommandPlanner
    from flowpilot.native_planner import FlowPilotToolSession

    literal = "OWNED_PRIVATE_ECHO_" * 45
    runtime, _, _, _ = owned_runtime()

    def unavailable(*args):
        raise AutomationError("Read failed: " + literal)

    runtime.observe_scope = unavailable
    goal = 'Write "' + literal + '"'
    if provider == "native":
        control = FlowPilotToolSession(runtime, goal, threading.Event())
        try:
            control.start()
            exported = control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": ""})
        finally:
            control.close()
    else:
        client = Client(
            [
                {"op": "observe", "app": "Owned unfamiliar app", "query": ""},
                {"op": "blocked", "detail": "Owned stop"},
            ]
        )
        with pytest.raises(AutomationError, match="Owned stop"):
            CommandPlanner(runtime, client).run(goal, threading.Event())
        exported = client.payloads
    assert "OWNED_PRIVATE_ECHO_" not in json.dumps(exported)


def test_uia_worker_errors_do_not_export_contextless_private_prefixes(monkeypatch):
    from flowpilot import uia_worker

    monkeypatch.setattr(uia_worker, "os", SimpleNamespace(name="posix"))
    responses = []
    requests = iter(
        [
            json.dumps(
                {
                    "generation": "owned",
                    "deadline_ns": time.monotonic_ns() + 10_000_000_000,
                    "operation": "owned",
                    "payload": {},
                }
            ).encode()
        ]
    )

    def receive(maximum):
        try:
            return next(requests)
        except StopIteration:
            raise EOFError from None

    def handler(*args):
        raise AutomationError("OWNED_PRIVATE_ECHO_" * 45)

    connection = SimpleNamespace(
        recv_bytes=receive,
        send_bytes=responses.append,
        close=lambda: None,
    )
    uia_worker._serve(connection, threading.Event(), handler, "owned", 2 * 1024 * 1024)
    assert len(responses) == 1
    assert b"OWNED_PRIVATE_ECHO_" not in responses[0]
    assert json.loads(responses[0])["error_type"] == "AutomationError"


def captured_choice():
    from flowpilot.jev import JevSelector

    selector = JevSelector.__new__(JevSelector)
    selector.api_key, selector.model = "owned-fixture", "owned-model"
    captured = []
    selector.request_choice = lambda body, criteria, cancel: captured.append(body) or "b0"
    return selector, captured


@pytest.mark.parametrize("route", ["browser", "goal"])
def test_choice_descriptions_use_the_complete_goal_redaction_context(route):
    from flowpilot.browser_agent import BrowserStep

    literal = "OWNED_PRIVATE_ECHO_" * 45
    goal = 'Fill Search with "' + literal + '" then click Go'
    action = Action("b0", "browser_click", {"label": literal, "role": "button"}, "Use button " + literal)
    selector, captured = captured_choice()
    if route == "browser":
        selector.select_browser(
            goal, BrowserStep("click Go", "click", "Go"), {"title": literal}, [action], [], threading.Event()
        )
    else:
        selector.select_goal(goal, Observation(title=literal), [action], [], threading.Event())
    assert "OWNED_PRIVATE_ECHO_" not in json.dumps(captured)


@pytest.mark.parametrize("route", ["browser", "goal", "precise"])
def test_choice_bounds_every_outgoing_label_and_keeps_local_bindings(route):
    from flowpilot.browser_agent import BrowserStep

    label = "x" * 600_000
    action = Action("b0", "browser_click", {"label": label, "name": label}, "Use button " + label)
    selector, captured = captured_choice()
    goal = "Click the matching button"
    if route == "browser":
        result = selector.select_browser(
            goal,
            BrowserStep("click Go", "click", "Go"),
            {"title": label, "controls": [{"name": label}]},
            [action],
            [],
            threading.Event(),
        )
    elif route == "goal":
        result = selector.select_goal(goal, Observation(title=label), [action], [], threading.Event())
    else:
        result = selector.select(goal, Observation(title=label), [action], threading.Event())
    assert result is action and len(action.args["label"]) == 600_000
    assert len(json.dumps(captured[0]).encode()) < 20_000
    assert len(captured[0]["questions"]["action"]["instructions"]) > 160
    if route != "precise":
        assert captured[0]["state"]["goal"] == goal


def test_oversized_original_intent_is_rejected_before_any_inference_request():
    from flowpilot.jev import MAX_CHOICE_REQUEST_BYTES, JevSelector, SelectionError

    selector = JevSelector.__new__(JevSelector)
    selector.transport = SimpleNamespace(post=lambda *args, **kwargs: pytest.fail("No request allowed"))
    with pytest.raises(SelectionError, match="snapshot budget"):
        selector.request_choice({"goal": "x" * MAX_CHOICE_REQUEST_BYTES}, {}, threading.Event())


@pytest.mark.parametrize("echo", ["STRASSE", "Straße", "straße"])
def test_outgoing_unicode_echo_redaction_uses_the_same_casefold_as_ranking(echo):
    from flowpilot.goals import GoalContext, _redact
    from flowpilot.jev import redact_request

    context = GoalContext.from_text('Write "straße"')
    action = Action("private", "wait", {"_goal_payloads": context.payloads}, "Private")
    assert redact_request("Title " + echo, [action]) == "Title [quoted text 1]"
    assert _redact("Title " + echo, context) == "Title [quoted text 1]"


def test_planning_redacts_long_echo_before_metadata_clipping():
    from flowpilot.goals import GoalContext
    from flowpilot.planning import PlanningFrame

    literal = "PRIVATE_ECHO_" * 40
    frame = PlanningFrame(Observation(title=literal, notes=[literal]), (), [])
    exported = frame.public(GoalContext.from_text('Write "' + literal + '"'))
    assert "PRIVATE_ECHO_" not in json.dumps(exported)
    assert exported["notes"] == ["[quoted text 1]"]


def test_stderr_reader_closes_the_stream_it_owns():
    from flowpilot.codex_rpc import CodexRPC

    stream = io.BytesIO(b"Owned ignored diagnostics")
    CodexRPC._drain_stderr(stream)
    assert stream.closed


def test_native_heading_keeps_full_local_echo_until_export_redaction():
    from flowpilot.jev import redact_request
    from flowpilot.native import NativeDesktop

    literal = "PRIVATE_ECHO_" * 40
    element = SimpleNamespace(
        CurrentIsPassword=False, GetCurrentPropertyValue=lambda key: "heading" if key == 30101 else 80051
    )
    control = SimpleNamespace(
        element_info=SimpleNamespace(control_type="Text", element=element, name=literal, runtime_id=[1])
    )
    metadata = NativeDesktop.heading_metadata(control)
    private = Action("private", "wait", {"_goal_payloads": [literal]}, "Private")
    assert "PRIVATE_ECHO_" not in json.dumps(redact_request(metadata, [private]))


@pytest.mark.parametrize("amount,expected", [(1, 49), (-1, 51)])
def test_container_scroll_uses_positive_up_and_negative_down(amount, expected):
    from test_native_operations import execute, fixture_control

    pattern = SimpleNamespace(CurrentVerticalScrollPercent=50, CurrentVerticallyScrollable=True)

    def scroll(horizontal, vertical):
        assert horizontal == 2
        pattern.CurrentVerticalScrollPercent += 1 if vertical == 4 else -1

    pattern.Scroll = scroll
    native, _, _, request = fixture_control(iface_scroll=pattern)
    request.update(kind="scroll_container", args={"amount": amount})
    receipt = execute(native, request)
    assert receipt.verified
    assert pattern.CurrentVerticalScrollPercent == expected


@pytest.mark.parametrize("changed", [False, True])
def test_supervised_keys_need_observed_change_and_dispatch_only_once(monkeypatch, changed):
    from flowpilot import native_legacy

    monkeypatch.setattr(native_legacy, "process_name", lambda hwnd: "owned.exe")
    state = {"value": "before", "calls": 0}

    def hotkey(*keys):
        state["calls"] += 1
        if changed:
            state["value"] = "after"

    control = SimpleNamespace(set_focus=lambda: None, has_keyboard_focus=lambda: True)
    native = SimpleNamespace(
        gui=SimpleNamespace(GetForegroundWindow=lambda: 10, GetWindowText=lambda hwnd: "Owned"),
        bound_editor=lambda hwnd, binding: control,
        input=SimpleNamespace(hotkey=hotkey),
        fingerprint=lambda hwnd: state["value"],
    )
    payload = {
        "hwnd": 10,
        "title": "Owned",
        "kind": "keys",
        "args": {"keys": ["ctrl", "f"], "_keys_control": {"runtime_id": [1]}},
    }
    receipt = native_legacy.handle(
        native, "legacy_dispatch", payload, threading.Event(), time.monotonic_ns() + 1_000_000_000
    )
    assert state["calls"] == 1
    assert receipt["verified"] is changed
    assert receipt["effect_verified"] is False


@pytest.mark.parametrize("bound_title", ["Original document", None])
def test_field_proof_refuses_changed_or_missing_bound_window_title(monkeypatch, bound_title):
    import win32process
    from test_uia_backend import backend

    monkeypatch.setattr(win32process, "GetWindowThreadProcessId", lambda hwnd: (1, 44))
    value = backend()
    value.native.gui.IsWindow = lambda hwnd: True

    def read(operation, payload, **kwargs):
        if payload["title"] != "Owned app":
            raise StaleBinding("Window changed")
        return {"value_sha256": "matching-hash"}

    value.uia.call = read
    requirement = SimpleNamespace(
        kind="field_value",
        expected="matching-hash",
        binding={
            "hwnd": 10,
            "args": {"_pid": 44, "_title": bound_title, "control": {"runtime_id": [1]}},
        },
    )
    assert value.read_requirement(requirement) is False


def test_default_file_roots_do_not_grant_the_repository_parent(tmp_path, monkeypatch):
    import dotenv

    import flowpilot.config as module

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(module, "ROOT", tmp_path / "project")
    monkeypatch.delenv("FLOWPILOT_FILE_ROOTS", raising=False)
    assert tmp_path not in module.Config.load().file_roots


def test_configuration_repr_does_not_expose_credentials():
    from flowpilot.config import Config

    config = Config(api_key="owned-secret-1", planner_key="owned-secret-2")
    assert "owned-secret" not in repr(config)
