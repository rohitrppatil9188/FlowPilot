"""A planner proposes; the running GUI's worker selects and dispatches once."""

import copy
import threading
from types import SimpleNamespace

import pytest

from flowpilot.goals import GoalContext
from flowpilot.models import Action, AutomationError, Observation, Result
from flowpilot.planning import PlanningFrame


def state():
    return Observation(21, "Owned unfamiliar app", [{"hwnd": 21, "pid": 101, "title": "Owned unfamiliar app"}],
        [{"name": "Available option", "type": "MenuItem", "runtime_id": [1, 2], "patterns": ["invoke"], "enabled": True}],
        uia_generation="worker-one")


class Backend:
    journal = None

    def __init__(self):
        self.state = state()
        self.apps = SimpleNamespace(snapshot=lambda: (), exact=lambda scope: ())
        self.native = SimpleNamespace(target=21)
        self.executed = []
        self.validated = []

    def candidates(self, intent, observation):
        control = observation.controls[0]
        assert intent.kind == "invoke"
        return [Action("u0", "invoke", {"control": control}, "Invoke available option", 21)]

    def validate(self, action):
        self.validated.append(action)

    def execute(self, action, cancel):
        self.executed.append(action)
        return Result(True, "Invocation accepted", operation="invoke", effect_verified=False)


class Selector:
    def __init__(self):
        self.calls = []

    def select_goal(self, goal, observation, choices, history, cancel):
        self.calls.append((goal, observation, choices))
        return choices[0]


def runtime():
    from flowpilot.planner_runtime import PlannerRuntime

    backend, selector, events = Backend(), Selector(), []
    runner = PlannerRuntime(backend, selector, emit=events.append, require_approval=False,
        observe=lambda scope, query: copy.deepcopy(backend.state))
    cancel = threading.Event()
    started = runner.handle({"op": "start", "goal": "Open the app and choose the requested option"}, cancel)
    return runner, backend, selector, events, cancel, started["session"]


def proposal(frame, session):
    return {"op": "act", "session": session, "frame": frame["frame"],
        "step": "Invoke the currently available option", "operations": [
            {"kind": "invoke", "target": "c0", "args": {}}]}


def test_typed_uia_planner_operation_uses_bound_runtime_id_not_option_name_alias():
    backend = Backend()
    frame = PlanningFrame(backend.state, (), [])
    choice = frame.resolve({"status": "action", "remaining": ["Select requested option"],
        "operation": {"kind": "invoke", "target": "c0", "args": {}}}, GoalContext.from_text("Select requested option"))
    action, = choice.bind(backend)
    assert choice.intent.args["runtime_id"] == [1, 2]
    assert action.args["control"]["runtime_id"] == [1, 2]


def test_bridge_snapshot_sends_no_input_and_actual_worker_uses_selector_and_engine():
    runner, backend, selector, events, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    assert not backend.executed and not selector.calls

    result = runner.handle(proposal(frame, session), cancel)

    assert result["status"] == "executed"
    assert len(backend.executed) == 1
    assert len(backend.validated) == 2
    assert selector.calls[0][0] == "Open the app and choose the requested option"
    assert selector.calls[0][1].task_progress["planner_step"]["instruction"].startswith("Invoke")
    assert result["effect_verified"] is False
    assert any(event["status"] == "action_selected" for event in events)
    assert any(event["status"] == "action_result" for event in events)


def test_identical_planner_operation_in_unchanged_state_is_refused_without_replay():
    runner, backend, _, events, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    first = runner.handle(proposal(frame, session), cancel)
    assert first["status"] == "executed"
    second = runner.handle(proposal(first["observation"], session), cancel)
    assert second["status"] == "needs_replan"
    assert "already ran in the current unchanged state" in second["detail"]
    assert len(backend.executed) == 1
    assert any(event["status"] == "planner_recovery" for event in events)


def test_verified_dispatch_survives_post_observation_failure_without_replay():
    runner, backend, _, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    reads = []

    def observe(scope, query):
        reads.append(scope)
        if backend.executed:
            raise AutomationError("Owned UI read deadline exceeded")
        return copy.deepcopy(backend.state)

    runner.observe_scope = observe
    result = runner.handle(proposal(frame, session), cancel)
    assert result["status"] == "executed" and result["verified"]
    assert result["observation"]["status"] == "observation_unavailable"
    assert result["observation"]["frame"] == "" and runner.session.frame_id == ""
    assert not runner.session.uncertain and len(backend.executed) == 1
    assert len(reads) == 2 and len(runner.session.history) == 1
    with pytest.raises(AutomationError, match="frame"):
        runner.handle(proposal(frame, session), cancel)
    runner.observe_scope = lambda scope, query: copy.deepcopy(backend.state)
    assert runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)["status"] == "observed"
    assert len(backend.executed) == 1


def test_failed_observation_invalidates_prior_frame_without_immediate_retry():
    runner, backend, _, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    reads = []

    def unavailable(scope, query):
        reads.append(scope)
        raise AutomationError("Owned UI read deadline exceeded")

    runner.observe_scope = unavailable
    result = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    assert result["status"] == "observation_unavailable" and result["frame"] == ""
    assert len(reads) == 1 and not backend.executed
    with pytest.raises(AutomationError, match="frame"):
        runner.handle(proposal(frame, session), cancel)


def test_planner_waits_read_only_for_cold_client_before_exporting_choices():
    runner, backend, _, _, _, session = runtime()
    reads, waits = [], []
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda delay: waits.append(delay) or False)

    def observe(scope, query):
        current = copy.deepcopy(backend.state)
        current.interaction_ready = len(reads) >= 3
        if not current.interaction_ready:
            current.controls = [{"type": "Group", "name": "", "patterns": ["invoke"]}]
        reads.append(current)
        return current

    runner.observe_scope = observe
    runner.session.history = [{"kind": "open_app", "verified": True}]
    reply = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    assert reply["state"].get("interaction_ready") is True
    assert reply["state"]["controls"][0]["name"] == "Available option"
    assert len(reads) == 5 and waits and not backend.executed


def test_planner_settling_does_not_wait_for_unrelated_provider_id_churn():
    runner, backend, _, _, _, session = runtime()
    reads = []
    cancel = SimpleNamespace(is_set=lambda: False, wait=lambda delay: False)

    def observe(scope, query):
        current = copy.deepcopy(backend.state)
        current.interaction_ready = True
        current.controls[0]["runtime_id"] = [1, len(reads)]
        current.landmarks = [{"name": "Ready page", "role": "heading", "runtime_id": [2, len(reads)]}]
        reads.append(current)
        return current

    runner.observe_scope = observe
    runner.session.history = [{"kind": "invoke", "verified": True}]
    reply = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    assert reply["status"] == "observed" and len(reads) == 2
    assert not backend.executed


def test_consumed_frame_cannot_replay_an_already_dispatched_action():
    runner, backend, _, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    request = proposal(frame, session)
    runner.handle(request, cancel)

    with pytest.raises(AutomationError, match="frame|consumed"):
        runner.handle(request, cancel)
    assert len(backend.executed) == 1


def test_current_target_drift_requires_new_planner_choices_before_input():
    runner, backend, selector, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    backend.state.controls[0]["runtime_id"] = [5, 7]
    result = runner.handle(proposal(frame, session), cancel)

    assert result["status"] == "needs_replan"
    assert not backend.executed and not selector.calls


def test_validation_drift_does_not_repeat_jev_on_the_same_external_frame():
    from flowpilot.models import StaleBinding

    runner, backend, selector, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    backend.validate = lambda action: (_ for _ in ()).throw(StaleBinding("Validation drift"))
    result = runner.handle(proposal(frame, session), cancel)
    assert result["status"] == "needs_replan"
    assert len(selector.calls) == 1 and not backend.executed


def test_dispatched_exception_is_reported_uncertain_and_never_retried():
    runner, backend, _, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)

    def uncertain(action, cancel):
        backend.executed.append(action)
        raise AutomationError("Effect could not be read")

    backend.execute = uncertain
    result = runner.handle(proposal(frame, session), cancel)
    assert result["status"] == "uncertain"
    assert len(backend.executed) == 1
    with pytest.raises(AutomationError, match="uncertain|reconcile"):
        runner.handle(proposal(result["observation"], session), cancel)
    assert len(backend.executed) == 1


def test_current_keyboard_target_cannot_be_rebound_to_a_replacement_window():
    runner, backend, selector, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    backend.state.foreground = 22
    backend.state.windows = [{"hwnd": 22, "pid": 202, "title": "Replacement app"}]
    backend.candidates = lambda intent, observation: [Action("k0", "keys", dict(intent.args), "Find", observation.foreground)]
    request = proposal(frame, session)
    request["operations"] = [{"kind": "keys", "target": "current", "args": {"keys": ["ctrl", "f"]}}]
    result = runner.handle(request, cancel)
    assert result["status"] == "needs_replan"
    assert not backend.executed and not selector.calls


def test_abandoned_planner_request_revokes_input_before_dispatch():
    from flowpilot.models import Cancelled
    from flowpilot.planner_bridge import RequestControl

    runner, backend, selector, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    abandoned = threading.Event()

    def choose(*args):
        abandoned.set()
        return args[2][0]

    selector.select_goal = choose
    with pytest.raises(Cancelled):
        runner.handle(proposal(frame, session), RequestControl(cancel, abandoned))
    assert not backend.executed


def test_operation_acceptance_does_not_mark_the_whole_task_journal_complete(tmp_path):
    from flowpilot.journal import TaskJournal

    runner, backend, _, _, cancel, session = runtime()
    runner.handle({"op": "end", "session": session}, cancel)
    backend.journal = TaskJournal(tmp_path)
    session = runner.handle({"op": "start", "goal": "Open the app and choose the requested option"}, cancel)["session"]
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    result = runner.handle(proposal(frame, session), cancel)
    assert result["effect_verified"] is False
    records = list(tmp_path.glob("*.json"))
    assert len(records) == 1
    receipt = backend.journal.load(records[0].stem)
    assert receipt["mode"] == "goal" and receipt["status"] == "active" and receipt["outcome"] is None


def test_planner_proposals_cannot_grant_themselves_filesystem_authority():
    runner, backend, _, _, cancel, session = runtime()
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    request = proposal(frame, session)
    request["authorized_mkdir"] = ["D:\\anything"]
    with pytest.raises(AutomationError, match="field|authority|request"):
        runner.handle(request, cancel)
    assert not backend.executed


def test_gui_admission_preserves_draft_and_refuses_busy_or_closed_controller():
    from flowpilot.planner_bridge import admission_error

    for flags in ({"busy": True}, {"closed": True}, {"draft": "user draft"}, {"queued": True}, {"pending": True}):
        inputs = dict(busy=False, closed=False, unavailable=False, draft="", queued=False, pending=False)
        inputs.update(flags)
        assert admission_error(**inputs)
    assert admission_error(busy=False, closed=False, unavailable=False, draft="", queued=False, pending=False) is None


def test_bridge_client_never_creates_a_second_desktop_backend(tmp_path):
    from flowpilot.planner_bridge import send_request

    with pytest.raises(AutomationError, match="running|bridge|connect"):
        send_request(tmp_path, {"op": "start", "goal": "Inspect app"})


def test_jev_receives_grounded_planner_step_without_replacing_the_original_goal():
    from test_jev_goals import goal_selector

    captured = []
    selector = goal_selector(choice="expand", capture=captured)
    observation = state()
    observation.task_progress = {"status": "unverified", "immediate_requirement": {"id": "r1", "kind": "select"},
        "planner_step": {"instruction": "Expand the picker to discover its current options", "operations": ["expand"]}}
    action = Action("expand", "expand", {}, "Expand current picker", 21)
    selector.select_goal("Open the app and select a different mode", observation, [action], [], threading.Event())
    assert captured[0]["state"]["goal"] == "Open the app and select a different mode"
    assert captured[0]["state"]["task_progress"]["planner_step"]["operations"] == ["expand"]
    assert "planner_step" in captured[0]["questions"]["action"]["instructions"]


def test_bridge_reuses_existing_exact_capability_route_and_reports_selector_split():
    from flowpilot.capabilities import direct_action

    runner, backend, selector, events, cancel, session = runtime()
    backend.direct_action = direct_action
    frame = runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    result = runner.handle(proposal(frame, session), cancel)
    assert result["status"] == "executed" and result["selection_route"] == "local"
    assert not selector.calls and len(backend.executed) == 1 and len(backend.validated) == 2
    assert any(e["status"] == "selection_route" and e["route"] == "local" for e in events)


def test_only_one_current_session_retains_original_goal_and_close_revokes_it():
    runner, backend, _, _, cancel, session = runtime()
    with pytest.raises(AutomationError, match="session|active"):
        runner.handle({"op": "start", "goal": "Replace task"}, cancel)
    ended = runner.handle({"op": "end", "session": session}, cancel)
    assert ended["status"] == "ended"
    with pytest.raises(AutomationError, match="session"):
        runner.handle({"op": "observe", "session": session, "app": "Owned unfamiliar app"}, cancel)
    assert not backend.executed


def test_verified_folder_tool_output_exposes_only_its_pinned_window_for_followup():
    from flowpilot.planner_runtime import PlannerRuntime

    backend, selector = Backend(), Selector()
    folder = {"hwnd": 21, "pid": 101, "title": "Owned folder", "class_name": "CabinetWClass", "shell_folder": True}
    backend.native.windows = lambda: [folder]
    backend.set_target = lambda hwnd: setattr(backend.native, "target", hwnd)
    backend.observe = lambda **kwargs: state()
    runner = PlannerRuntime(backend, selector)
    observed = runner._observe_output_window(dict(folder), "")
    assert observed.foreground == 21 and observed.windows == [folder]
    folder["pid"] = 999
    assert runner._observe_output_window({"hwnd": 21, "pid": 101, "class_name": "CabinetWClass"}, "").foreground == 0


def test_owner_authenticated_json_bridge_forwards_only_to_supplied_gui_submitter(tmp_path):
    from flowpilot.planner_bridge import PlannerServer, send_request

    received = []

    def submit(job):
        received.append(job.request)
        job.finish({"status": "received_by_gui"})

    server = PlannerServer(tmp_path, submit)
    try:
        assert send_request(tmp_path, {"op": "observe", "session": "fixture"}) == {"status": "received_by_gui"}
        assert received == [{"op": "observe", "session": "fixture"}]
    finally:
        server.close()
    assert not server.path.exists()


def test_palette_preserves_draft_and_queues_bridge_jobs_on_existing_worker(tk_root):
    import tkinter as tk

    from flowpilot.config import Config
    from flowpilot.planner_bridge import PlannerJob
    from flowpilot.ui import Palette

    palette = Palette(tk.Toplevel(tk_root), Config(selector="deterministic"), start_worker=False, register_hotkeys=False)
    try:
        palette.entry.set_text("user draft")
        blocked = PlannerJob({"op": "observe"})
        palette.consume({"status": "planner_request", "job": blocked})
        assert blocked.response.get_nowait()["status"] == "busy"
        assert palette.entry.get() == "user draft" and palette.jobs.empty()
        palette.entry.set_text("")
        accepted = PlannerJob({"op": "observe"})
        palette.consume({"status": "planner_request", "job": accepted})
        assert palette.jobs.get_nowait() is accepted
        assert palette.busy and not accepted.abandoned.is_set()
        palette.consume({"status": "idle"})
    finally:
        palette.close()
