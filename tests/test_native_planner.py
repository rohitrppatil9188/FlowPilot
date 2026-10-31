import importlib
import importlib.util
import sys
import threading

import pytest

from flowpilot.models import AutomationError, Cancelled


def component():
    assert importlib.util.find_spec("flowpilot.native_planner"), "Native CLI tool connector is missing"
    return importlib.import_module("flowpilot.native_planner")


@pytest.fixture
def protocol_server(tmp_path):
    path = tmp_path / "owned_native_codex.py"
    path.write_text('''import json,sys
def send(value): print(json.dumps(value),flush=True)
thread = 0
for line in sys.stdin:
    req=json.loads(line)
    if 'id' not in req: continue
    method=req.get('method')
    if method=='initialize': result={}
    elif method=='account/read': result={'requiresOpenaiAuth':False}
    elif method=='thread/start':
        thread+=1
        assert req['params']['dynamicTools']
        assert req['params']['config']['features']['computer_use'] is False
        result={'thread':{'id':'thread'+str(thread)},'model':'owned-native-model'}
    elif method=='turn/start':
        assert 'outputSchema' not in req['params']
        tid='thread'+str(thread)
        send({'id':req['id'],'result':{'turn':{'id':'turn1'}}})
        def call(name,args,index):
            params={'threadId':tid,'turnId':'turn1','callId':'call'+str(index),'tool':name,'arguments':args}
            send({'method':'item/started','params':{'threadId':tid,'turnId':'turn1','item':{'id':'i'+str(index),'type':'dynamicToolCall','tool':name}}})
            send({'id':'server'+str(index),'method':'item/tool/call','params':params})
            answer=json.loads(sys.stdin.readline())
            assert answer['id']=='server'+str(index)
            value=json.loads(answer['result']['contentItems'][0]['text'])
            send({'method':'item/completed','params':{'threadId':tid,'turnId':'turn1','item':{'id':'i'+str(index),'type':'dynamicToolCall','tool':name}}})
            return value
        observed=call('flowpilot_interpret',{'requirements':[
            {'id':'r0','kind':'open_app','expected':'Owned unfamiliar app','binding_json':'{}','persistent':False},
            {'id':'r1','kind':'visit','expected':'Alpha','binding_json':'{}','persistent':True}],
            'app':'Owned unfamiliar app','query':'Alpha'},1)
        snapshot=observed['observation']['snapshot']
        call('flowpilot_choose_and_execute',{'snapshot':snapshot,'step':'Visit Alpha',
            'operations':[{'kind':'invoke','target':'c0','args_json':'{}'}],
            'requirement':'r1','outcome_json':'{"kind":"visit","expected":"Alpha"}'},2)
        send({'method':'turn/completed','params':{'threadId':tid,'turn':{'id':'turn1','status':'completed'}}})
        continue
    else: result={}
    send({'id':req['id'],'result':result})
''', encoding="utf-8")
    return [sys.executable, "-u", str(path)]


def test_real_cli_protocol_drives_owned_worker_without_text_proposals(protocol_server, tmp_path):
    from test_command_planner import owned_runtime

    from flowpilot.codex_rpc import CodexRPC

    mod = component()
    runtime, backend, selector, events = owned_runtime()
    client = mod.CodexNativeClient(CodexRPC(protocol_server, cwd=tmp_path, timeout=3), workspace=tmp_path)
    pids = []
    try:
        for _ in range(2):
            backend.state.landmarks = []
            result = mod.NativeCommandPlanner(runtime, client).run(
                "Open Owned unfamiliar app and go to Alpha", threading.Event())
            assert result["status"] == "complete" and not result["progress"]["remaining"]
            assert runtime.session is None
            pids.append(client.rpc.pid)
        assert len(backend.executed) == 2 and len(selector.calls) == 2
        assert len(set(pids)) == 1
        assert len([e for e in events if e.get("status") == "native_tool_call"]) == 4
    finally:
        client.close()


def test_snapshot_token_prevents_c0_from_inheriting_another_observation():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    control = mod.FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    try:
        control.start()
        first = control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        reply = control.call("flowpilot_choose_and_execute", {"snapshot": first["snapshot"], "step": "Old ref",
            "operations": [{"kind": "invoke", "target": "c0", "args_json": "{}"}],
            "requirement": None, "outcome_json": None})
        assert reply["status"] == "needs_replan" and not backend.executed
    finally:
        control.close()


def test_native_final_claim_does_not_complete_original_task():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()

    class ClaimingClient:
        def begin_task(self, goal, cancel): pass
        def drive(self, state, control, cancel): return "Everything is complete"
        def finish_task(self): pass

    with pytest.raises(AutomationError, match="unverified|remaining|unfinished"):
        mod.NativeCommandPlanner(runtime, ClaimingClient()).run(
            "Open Owned unfamiliar app and go to Alpha", threading.Event())
    assert not backend.executed and runtime.session is None


def test_cancellation_before_native_tool_call_prevents_input():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    cancel = threading.Event()
    control = mod.FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", cancel)
    control.start()
    cancel.set()
    try:
        with pytest.raises(Cancelled):
            control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        assert not backend.executed
    finally:
        control.close()


def test_uncertain_native_dispatch_freezes_followup_calls():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    def uncertain(action, cancel):
        backend.executed.append(action)
        raise AutomationError("Owned effect could not be read")
    backend.execute = uncertain
    control = mod.FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    control.start()
    try:
        frame = control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        with pytest.raises(AutomationError, match="Uncertain|uncertain") as failure:
            control.call("flowpilot_choose_and_execute", {"snapshot": frame["snapshot"], "step": "Invoke",
                "operations": [{"kind": "invoke", "target": "c0", "args_json": "{}"}],
                "requirement": None, "outcome_json": None})
        assert "Owned effect could not be read" in str(failure.value)
        with pytest.raises(AutomationError, match="Uncertain|uncertain"):
            control.call("flowpilot_progress", {})
        assert len(backend.executed) == 1
    finally:
        control.close()


def test_rejected_tool_format_still_carries_a_fresh_observation():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    control = mod.FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    control.start()
    try:
        control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        reply = control.call("flowpilot_observe",
                             {"app": "Owned unfamiliar app", "query": "Alpha", "unregistered": True})
        assert reply["status"] == "needs_replan"
        assert reply.get("observation", {}).get("state", {}).get("controls") is not None
        assert not backend.executed
    finally:
        control.close()


def test_action_attempts_without_requirement_progress_count_toward_honest_stop():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    control = mod.FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    control.start()
    try:
        frame = control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        rejected = control.call("flowpilot_choose_and_execute", {"snapshot": "stale-snapshot",
            "step": "Invoke again", "operations": [{"kind": "invoke", "target": "c0", "args_json": "{}"}],
            "requirement": None, "outcome_json": None})
        assert rejected["status"] == "needs_replan"
        assert control.act_attempts == 1  # an attempt without new verified progress
        assert not backend.executed
        control.act_attempts = control.NO_PROGRESS_LIMIT
        with pytest.raises(AutomationError, match="No original requirement was verified"):
            control.call("flowpilot_choose_and_execute", {"snapshot": frame["snapshot"], "step": "Invoke again",
                "operations": [{"kind": "invoke", "target": "c0", "args_json": "{}"}],
                "requirement": None, "outcome_json": None})
        assert not backend.executed
    finally:
        control.close()


def test_completed_task_reply_ends_the_session_and_directs_the_planner_to_stop():
    from test_command_planner import owned_runtime

    mod = component()
    runtime, backend, _, _ = owned_runtime()
    control = mod.FlowPilotToolSession(runtime, "Open Owned unfamiliar app and go to Alpha", threading.Event())
    control.start()
    try:
        control.call("flowpilot_interpret", {"requirements": [
            {"id": "r1", "kind": "visit", "expected": "Alpha", "binding_json": "{}", "persistent": True}],
            "app": None, "query": None})
        control.call("flowpilot_observe", {"app": "Owned unfamiliar app", "query": "Alpha"})
        progress = control.runtime.session.progress
        progress.coverage_complete = True
        for requirement in progress.requirements:
            requirement.verified = True
        reply = control.call("flowpilot_progress", {})
        assert control.result is not None
        assert control.result["status"] == "complete"
        assert "Do not call any more tools" in control.result["instruction"]
        assert runtime.session is None and reply == control.result
    finally:
        control.close()


def test_background_typed_target_is_refused_before_dispatch_in_validation():
    from types import SimpleNamespace

    from flowpilot.backend import WindowsBackend
    from flowpilot.models import Action, StaleBinding

    backend = object.__new__(WindowsBackend)
    checks = []
    backend.native = SimpleNamespace(ensure_safe=lambda hwnd: None,
                                    gui=SimpleNamespace(GetForegroundWindow=lambda: 99))
    backend.uia = SimpleNamespace(call=lambda *args, **kwargs: checks.append(True))
    backend.candidate_cancel = threading.Event()
    action = Action("owned", "invoke", {"_uia_bound": True, "_uia_generation": "owned",
        "_pid": 1, "_title": "Owned", "foreground": 10,
        "control": {"name": "Next", "runtime_id": [1]}}, "Invoke Next", 10)
    with pytest.raises(StaleBinding, match="foreground|background|focus"):
        backend.validate(action)
    assert not checks


def test_scoped_native_observation_reports_background_without_unrelated_labels():
    from types import SimpleNamespace

    from flowpilot.goals import GoalContext
    from flowpilot.native import NativeDesktop
    from flowpilot.planning import PlanningFrame

    native = object.__new__(NativeDesktop)
    native.target = 10
    native.gui = SimpleNamespace(IsWindow=lambda hwnd: True, GetForegroundWindow=lambda: 99,
                                GetWindowText=lambda hwnd: "Owned target")
    native.windows = lambda: []
    native.foreground_dialog = lambda hwnd: 0
    native.ensure_safe = lambda hwnd: None
    native.desktop = SimpleNamespace(window=lambda **kwargs: SimpleNamespace(
        wrapper_object=lambda: SimpleNamespace(descendants=lambda: [])))
    observed = native.observe()
    assert getattr(observed, "target_focused", None) is False
    state = PlanningFrame(observed, (), []).public(GoalContext.from_text("Visit Next"))
    assert state["current"].get("is_foreground") is False
    assert "99" not in str(state["current"])
